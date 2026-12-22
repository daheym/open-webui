<script lang="ts">
	import { getContext, onDestroy } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18n } from 'i18next';
	import { config, showSettings, user } from '$lib/stores';
	import { contextLabels } from '$lib/i18n/contextWindow';
	import { canEditInterface } from '$lib/utils/settings-access';
	import { type contextMeter, percentLabel } from '$lib/utils/contextWindow';
	import Dropdown from '$lib/components/common/Dropdown.svelte';
	import Tooltip from '$lib/components/common/Tooltip.svelte';
	import SettingsSelect from '$lib/components/common/SettingsSelect.svelte';
	import AdjustmentsHorizontal from '$lib/components/icons/AdjustmentsHorizontal.svelte';
	import ExclamationTriangle from '$lib/components/icons/ExclamationTriangle.svelte';
	import ContextWindowLimit from './ContextWindowLimit.svelte';
	import Spinner from '$lib/components/common/Spinner.svelte';
	import Collapse from '$lib/components/icons/Collapse.svelte';

	export let context: ReturnType<typeof contextMeter>;
	export let onCompact: (() => void) | undefined;
	export let compactDisabled: boolean;
	export let compacting: boolean;
	export let modelAvailable: boolean;

	const i18n = getContext<Writable<I18n>>('i18n');
	let show = false;
	let inspected = '';
	$: label = contextLabels($i18n);
	$: compactHint = compacting
		? label('working')
		: !modelAvailable
			? label('unavailable')
			: compactDisabled
				? label('wait')
				: label('compact') + ' · ' + label('compactHint');
	$: canEdit = canEditInterface({ user: $user, config: $config });
	$: ({ windows, primary, mode, reading: meter, threshold } = context);
	$: current = windows.find(({ id }) => id === inspected) ?? primary;
	$: details = current === primary ? meter : context.read(current);
	$: format = new Intl.NumberFormat($i18n.language);
	$: short = new Intl.NumberFormat($i18n.language, { maximumFractionDigits: 1 });
	$: speedFormat = new Intl.NumberFormat($i18n.language, {
		minimumFractionDigits: 1,
		maximumFractionDigits: 1
	});
	// A paused tool or a stalled provider can leave the reply open without new deltas.
	let expiryTimer: ReturnType<typeof setTimeout>;
	let fresh = false;
	$: expiresAt = context.rate?.expiresAt ?? 0;
	$: {
		clearTimeout(expiryTimer);
		const remaining = expiresAt - performance.now();
		fresh = remaining > 0;
		if (remaining > 0) expiryTimer = setTimeout(() => (fresh = false), remaining);
	}
	onDestroy(() => clearTimeout(expiryTimer));
	$: rate = fresh ? context.rate : undefined;
	$: rateLabel = label(rate?.estimated ? 'estimatedRate' : 'rate');
	$: speed = rate
		? (rate.estimated ? '≈' : '') + speedFormat.format(rate.tokensPerSecond) + ' t/s'
		: '';
	const abbreviated = (value: number, numbers: Intl.NumberFormat) => {
		if (value >= 1_000_000) return numbers.format(value / 1_000_000) + 'm';
		if (value >= 1_000) return numbers.format(value / 1_000) + 'k';
		return String(value);
	};
	$: percent = percentLabel(meter.percent);
	$: reading =
		mode === 'remaining' && meter.remaining !== null
			? abbreviated(meter.remaining, short)
			: mode === 'ratio' && meter.capacity
				? abbreviated(meter.used, short) + ' / ' + abbreviated(meter.capacity, short)
				: mode === 'tokens' || meter.percent === null
					? abbreviated(meter.used, short)
					: percent;
	$: caption = [
		label('title'),
		label('tokens') +
			' ' +
			format.format(meter.used) +
			(meter.capacity ? ' / ' + format.format(meter.capacity) + ' (' + percent + ')' : ''),
		meter.remaining !== null ? label('remaining') + ' ' + format.format(meter.remaining) : '',
		meter.estimated ? label('estimated') : '',
		rate ? rateLabel + ' ' + short.format(rate.tokensPerSecond) : '',
		!meter.capacity ? label('unknownUsed') : '',
		meter.level === 'full' ? label('full') : meter.level === 'warning' ? label('near') : ''
	]
		.filter(Boolean)
		.join(' · ');
	const tone = (level: string) =>
		level === 'full'
			? 'text-red-600 dark:text-red-400'
			: level === 'warning'
				? 'text-amber-700 dark:text-amber-400'
				: 'text-teal-600 dark:text-teal-400';
</script>

{#if onCompact}
	<Tooltip content={compactHint} placement="top" className="shrink-0 self-center">
		<button
			type="button"
			data-context-compact
			aria-label={label('compact')}
			aria-busy={compacting}
			disabled={compactDisabled || !modelAvailable}
			class="flex size-[1.875rem] items-center justify-center rounded-lg text-base-600 hover:bg-base-100/60 disabled:opacity-40 dark:text-base-300 dark:hover:bg-base-800"
			on:click={onCompact}
		>
			{#if compacting}
				<Spinner className="size-4" />
			{:else}
				<Collapse className="size-[1.125rem]" />
			{/if}
		</button>
	</Tooltip>
{/if}

<Dropdown
	bind:show
	role="dialog"
	ariaLabel={label('title')}
	side="top"
	align="end"
	visualViewportAware
	onOpenChange={() => (inspected = '')}
>
	<Tooltip
		content={show ? '' : caption}
		placement="top"
		touch={false}
		className="shrink-0 self-center"
	>
		<button
			type="button"
			data-context-window
			data-level={meter.level}
			aria-label={caption}
			class="inline-flex h-[1.875rem] min-w-[1.875rem] shrink-0 items-center justify-center gap-1.5 rounded-lg px-1.5 text-xs tabular-nums transition-colors hover:bg-base-100/60 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 dark:hover:bg-base-800 {meter.level ===
			'normal'
				? 'text-base-600 dark:text-base-300'
				: tone(meter.level)}"
		>
			<svg
				class="size-4 shrink-0 -rotate-90"
				viewBox="0 0 20 20"
				fill="none"
				stroke-width="2.6"
				aria-hidden="true"
			>
				<circle
					cx="10"
					cy="10"
					r="8"
					stroke="currentColor"
					stroke-dasharray={meter.capacity ? undefined : '3 2'}
					class="text-base-300 dark:text-base-600"
				/>
				{#if meter.percent}
					<circle
						cx="10"
						cy="10"
						r="8"
						stroke="currentColor"
						pathLength="100"
						stroke-dasharray={Math.min(100, Math.max(1, meter.percent)) + ' 100'}
						stroke-linecap="round"
						class={tone(meter.level)}
					/>
				{/if}
			</svg>
			{#if mode !== 'ring'}
				<span class="flex flex-col items-start leading-tight" dir="ltr">
					<span class="meter-value max-w-[7rem] truncate" data-mode={mode}
						>{meter.estimated && reading !== '<1%' ? '≈' : ''}{reading}</span
					>
					{#if rate}
						<span
							data-generation-rate
							class="whitespace-nowrap text-[0.6875rem] text-base-600 dark:text-base-300"
						>
							{speed}
						</span>
					{/if}
				</span>
			{:else if meter.level !== 'normal'}
				<ExclamationTriangle className="size-3.5" />
			{/if}
		</button>
	</Tooltip>
	<div
		slot="content"
		class="app-dropdown-menu w-80 max-w-[calc(100vw-1rem)] rounded-2xl border border-base-100 bg-base-0 p-4 text-xs text-base-700 shadow-lg dark:border-base-800 dark:bg-base-850 dark:text-base-200"
	>
		<div class="flex items-center justify-between gap-2">
			<h3 class="font-medium text-sm text-base-900 dark:text-base-100">{label('title')}</h3>
			{#if canEdit}
				<Tooltip content={label('settings')} placement="top">
					<button
						type="button"
						class="-me-1 rounded-md p-1 hover:bg-base-100 dark:hover:bg-base-800"
						aria-label={label('settings')}
						on:click={() => {
							show = false;
							showSettings.set('general');
						}}><AdjustmentsHorizontal /></button
					>
				</Tooltip>
			{/if}
		</div>
		{#if windows.length > 1}
			<SettingsSelect
				ariaLabel={label('model')}
				value={current?.id ?? ''}
				className="my-1 w-full"
				on:change={(event) => (inspected = (event.target as HTMLSelectElement).value)}
			>
				{#each windows as model (model.id)}
					<option value={model.id}>{model.name}</option>
				{/each}
			</SettingsSelect>
			<p class="text-[0.6875rem] text-base-500 dark:text-base-400">{label('tightest')}</p>
		{:else if current}
			<div class="truncate text-base-500 dark:text-base-400" title={current.id}>{current.name}</div>
		{/if}
		<div class="mt-3 flex items-baseline justify-between gap-2">
			<span class="text-xl font-medium tabular-nums text-base-900 dark:text-base-100" dir="ltr">
				{#if details.percent !== null}{percentLabel(details.percent)}{:else}{format.format(
						details.used
					)}{/if}
			</span>
			<span class="text-base-500 dark:text-base-400">
				{details.estimated
					? label('estimated')
					: details.used
						? label('reported')
						: label('tokens')}
			</span>
		</div>
		{#if details.percent !== null}
			<div
				class="mt-1.5 h-1.5 overflow-hidden rounded-full bg-base-100 dark:bg-base-700"
				aria-hidden="true"
			>
				<div
					class="h-full rounded-full bg-current {tone(details.level)}"
					style:width={Math.min(100, details.percent ? Math.max(1, details.percent) : 0) + '%'}
				></div>
			</div>
		{/if}
		{#if details.level !== 'normal'}
			<div class="mt-2 flex items-center gap-1.5 font-medium {tone(details.level)}">
				<ExclamationTriangle />{details.level === 'full' ? label('full') : label('near')}
			</div>
		{/if}
		<dl
			class="mt-3 grid grid-cols-[1fr_auto] gap-x-3 gap-y-1.5 text-base-600 dark:text-base-300 [&>dd]:text-end [&>dd]:tabular-nums"
		>
			<dt>{label('tokens')}</dt>
			<dd>{format.format(details.used)}</dd>
			{#if rate && rate.model === current?.id}
				<dt>{rateLabel}</dt>
				<dd dir="ltr">{speed}</dd>
			{/if}
			{#if details.draft}
				<dt class="ps-2 text-base-500 dark:text-base-400">{label('draftTokens')}</dt>
				<dd class="text-base-500 dark:text-base-400">+{format.format(details.draft)}</dd>
			{/if}
			<dt>{current?.capacity ? label(current.source) : label('capacity')}</dt>
			<dd>{details.capacity ? format.format(details.capacity) : label('unknown')}</dd>
			{#if details.remaining !== null}
				<dt>{label('remaining')}</dt>
				<dd>{format.format(details.remaining)}</dd>
			{/if}
			{#if details.capacity && details.used > details.capacity}
				<dt>{label('over')}</dt>
				<dd class={tone('full')}>{format.format(details.used - details.capacity)}</dd>
			{/if}
			{#if threshold && windows.length === 1}
				<dt>{label('compaction')}</dt>
				<dd>{format.format(threshold)}</dd>
			{/if}
		</dl>
		{#if !details.capacity || details.estimated}
			<p class="mt-2 text-[0.6875rem] leading-4 text-base-500 dark:text-base-400">
				{!current ? label('noModel') : !details.capacity ? label('noLimit') : ''}
				{details.estimated ? label('estimateNote') : ''}
			</p>
		{/if}
		{#if current && canEdit}
			{#key current.id}
				<ContextWindowLimit model={current} />
			{/key}
		{/if}
	</div>
</Dropdown>

<style>
	/* Leave room for the model picker in narrow panels and on small phones. */
	@container composer-controls (max-width: 21rem) {
		.meter-value {
			display: none;
		}
	}
	@container composer-controls (max-width: 26rem) {
		.meter-value[data-mode='ratio'] {
			display: none;
		}
	}
</style>
