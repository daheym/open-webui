import type { Model } from '$lib/stores';
import { estimateTokens } from './contextUsage';

export const displayModes = ['percent', 'ratio', 'tokens', 'remaining', 'ring', 'hidden'] as const;
export type ContextDisplay = (typeof displayModes)[number];
export type WindowLimit = { id: string; tokens: number };
export type ContextSettings = {
	contextWindowDisplay?: ContextDisplay;
	contextWindowWarning?: number;
	contextWindowDraft?: boolean;
	contextWindowLimits?: WindowLimit[];
};

export type ContextReading = {
	tokens: number;
	source: string;
	model?: string;
	threshold?: number | null;
	rate?: { tokensPerSecond: number; estimated: boolean; model: string; expiresAt: number };
};

const record = (value: unknown): Record<string, unknown> =>
	value && typeof value === 'object' && !Array.isArray(value)
		? (value as Record<string, unknown>)
		: {};

// The server supplies this deployment flag alongside the upstream feature switches.
// Older servers omit it and retain their configured automatic threshold.
export function manualCompactionOnly(features: unknown) {
	return record(features).context_compaction_manual_only === true;
}

export function tokenLimit(value: unknown): number | null {
	if (typeof value === 'string' && /^\d+$/.test(value.trim())) value = Number(value);
	return typeof value === 'number' && Number.isSafeInteger(value) && value > 0 ? value : null;
}

export function compactionPercent(value: unknown) {
	const percent =
		typeof value === 'string' && value.endsWith('%') ? tokenLimit(value.slice(0, -1)) : null;
	return percent && percent <= 100 ? percent : null;
}

export function compactionDefaults(features: unknown) {
	const config = record(features);
	const tokens = tokenLimit(config.context_compaction_token_threshold);
	const percent = tokenLimit(config.context_compaction_threshold_percentage);
	return {
		tokens,
		percent: percent && percent <= 100 ? percent : null,
		cap: tokenLimit(config.context_compaction_token_cap) ?? tokens
	};
}

// Match the server's trigger. A personal display limit only affects the meter.
export function compactionThreshold(
	override: unknown,
	window: ModelWindow | undefined,
	features: unknown
) {
	const defaults = compactionDefaults(features);
	const percent = compactionPercent(override) ?? defaults.percent;
	const limit = window?.detected;
	const threshold =
		tokenLimit(override) ??
		(percent && limit ? Math.max(1, Math.floor((limit * percent) / 100)) : defaults.tokens);
	return threshold && defaults.cap ? Math.min(threshold, defaults.cap) : threshold;
}

export function contextPreferences(settings?: ContextSettings | null) {
	const mode = settings?.contextWindowDisplay;
	const warning = tokenLimit(settings?.contextWindowWarning);
	return {
		mode: mode && displayModes.includes(mode) ? mode : 'percent',
		warning: warning && warning <= 100 ? warning : 80,
		draft: settings?.contextWindowDraft !== false,
		limits: Array.isArray(settings?.contextWindowLimits)
			? settings.contextWindowLimits.filter(
					(limit) => typeof limit?.id === 'string' && tokenLimit(limit.tokens) !== null
				)
			: []
	};
}

// A completion cap and a compaction threshold are both independent of the context window.
function providerLimit(model: unknown) {
	const entry = record(model);
	const openai = record(entry.openai);
	const ollama = record(entry.ollama);
	const meta = record(record(entry.info).meta);
	for (const source of [openai, entry, ollama, meta]) {
		const served = tokenLimit(source.max_model_len);
		if (served) return served;
	}
	for (const source of [openai, entry, ollama, meta]) {
		const context = tokenLimit(source.context_length) ?? tokenLimit(source.context_window);
		const provider = tokenLimit(record(source.top_provider).context_length);
		if (context && provider) return Math.min(context, provider);
		if (context || provider) return context ?? provider;
	}
	return null;
}

export function modelWindow(id: string, models: Model[], numCtx: unknown, limits: WindowLimit[]) {
	const model = models.find((item) => item.id === id);
	const baseId = record(model?.info).base_model_id;
	const base = baseId && models.find((item) => item.id === baseId);
	const override = tokenLimit(limits.find((limit) => limit.id === id)?.tokens);
	const configured =
		model?.owned_by === 'ollama'
			? (tokenLimit(numCtx) ?? tokenLimit(record(model.info?.params).num_ctx))
			: null;
	const detected = configured ?? providerLimit(model) ?? providerLimit(base);
	return {
		id,
		name: model?.name || id,
		capacity: override ?? detected,
		override,
		detected,
		source: override ? 'custom' : configured ? 'configured' : detected ? 'provider' : 'unknown'
	} as const;
}

export type ModelWindow = ReturnType<typeof modelWindow>;

// Multiple selected models receive the same prompt. Show the tightest known window
// and keep every model, including those without metadata, available for inspection.
export function tightestWindow(windows: ModelWindow[]) {
	return windows.reduce<ModelWindow | undefined>(
		(current, next) =>
			!current || (next.capacity && (!current.capacity || next.capacity < current.capacity))
				? next
				: current,
		undefined
	);
}

export function selectedWindows(
	selected: string[],
	models: Model[],
	numCtx: unknown,
	limits: WindowLimit[]
) {
	return [...new Set(selected.filter(Boolean))].map((id) =>
		modelWindow(id, models, numCtx, limits)
	);
}

export function windowReading(
	usage: ContextReading | null,
	window: ModelWindow | undefined,
	system: string,
	prompt: string,
	warning: number,
	hasFiles = false
) {
	const history = usage ? (tokenLimit(usage.tokens) ?? 0) : estimateTokens(system);
	const draft = prompt.trim() ? estimateTokens(prompt) + 4 : 0;
	const used = history + draft;
	const capacity = window?.capacity ?? null;
	// Multiply first so exact thresholds such as 29% do not round down to 28.999 percent.
	const percent = capacity ? (used * 100) / capacity : null;
	const remaining = capacity ? Math.max(0, capacity - used) : null;
	const estimated =
		hasFiles ||
		(used > 0 &&
			(draft > 0 || usage?.source !== 'reported' || !!(usage.model && usage.model !== window?.id)));
	const level =
		percent !== null && percent >= 100
			? 'full'
			: percent !== null && percent >= warning
				? 'warning'
				: 'normal';
	return { history, draft, used, capacity, percent, remaining, estimated, level };
}

// Never round a nonempty prompt down to 0% or a nearly full window up to 100%.
export function percentLabel(percent: number | null) {
	if (percent === null) return '—';
	if (percent > 0 && percent < 1) return '<1%';
	if (percent > 100 && percent < 101) return '>100%';
	return Math.floor(percent) + '%';
}

export function contextMeter(
	windows: ModelWindow[],
	usage: ContextReading | null,
	prompt: string,
	system: string,
	prefs: ReturnType<typeof contextPreferences>,
	hasFiles: boolean
) {
	const primary = tightestWindow(windows);
	const draft = prefs.draft ? prompt : '';
	const read = (model: ModelWindow | undefined) =>
		windowReading(usage, model, system, draft, prefs.warning, hasFiles);
	return {
		windows,
		primary,
		read,
		reading: read(primary),
		mode: prefs.mode,
		rate: usage?.rate,
		threshold: usage?.threshold
	};
}
