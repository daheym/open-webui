import { describe, expect, it } from 'vitest';
import { createInstance } from 'i18next';
import type { Model } from '$lib/stores';
import { contextLabels } from '$lib/i18n/contextWindow';
import {
	captureUsageCheckpoint,
	estimateRequestTokens,
	measureRequestTokens
} from './contextUsage';
import {
	compactionThreshold,
	contextPreferences,
	modelWindow,
	percentLabel,
	tightestWindow,
	tokenLimit,
	windowReading
} from './contextWindow';

const model = (fields: Record<string, unknown> = {}) =>
	({ id: 'm', name: 'Model', owned_by: 'openai', ...fields }) as Model;
const capacity = (fields: Record<string, unknown>, numCtx?: number) =>
	modelWindow('m', [model(fields)], numCtx, []).capacity;

describe('context capacity', () => {
	it('recognizes served limits, nested provider metadata and numeric strings', () => {
		expect(capacity({ max_model_len: 131072, context_length: 262144 })).toBe(131072);
		expect(capacity({ openai: { max_model_len: '32768' } })).toBe(32768);
		expect(
			capacity({ openai: { context_length: 16384, top_provider: { context_length: 8192 } } })
		).toBe(8192);
		expect(capacity({ info: { meta: { context_window: 8192 } } })).toBe(8192);
	});
	it('never substitutes output, compaction or unrelated Ollama settings for capacity', () => {
		expect(
			capacity({ max_tokens: 32, compact_token_threshold: 500, max_completion_tokens: 100 }, 4096)
		).toBeNull();
		for (const bad of [false, 0, '0', 2.5, '2e3', '4k', null, [], Infinity, -1, 2 ** 53]) {
			expect(tokenLimit(bad)).toBeNull();
		}
	});
	it('uses active Ollama context settings and a visible base model when available', () => {
		expect(capacity({ owned_by: 'ollama', ollama: { context_length: 64000 } }, 2048)).toBe(2048);
		const preset = model({ id: 'preset', info: { base_model_id: 'm' } });
		expect(modelWindow('preset', [preset, model({ context_length: 42 })], null, []).capacity).toBe(
			42
		);
	});
	it('keeps per-model overrides separate and follows the smallest known window', () => {
		const models = [model({ context_length: 32768 }), model({ id: 'other', context_length: 8192 })];
		const windows = ['unknown', 'other', 'm'].map((id) =>
			modelWindow(id, models, null, [{ id: 'm', tokens: 4096 }])
		);
		expect(windows.map(({ capacity }) => capacity)).toEqual([null, 8192, 4096]);
		expect(tightestWindow(windows)).toMatchObject({ id: 'm', source: 'custom', detected: 32768 });
		expect(tightestWindow([])).toBeUndefined();
	});
});

describe('automatic compaction', () => {
	const defaults = {
		context_compaction_token_threshold: 80000,
		context_compaction_token_cap: 100000,
		context_compaction_threshold_percentage: 80
	};
	const window = modelWindow('m', [model({ max_model_len: 131072 })], null, [
		{ id: 'm', tokens: 1000 }
	]);
	it('uses the serving window despite display overrides and caps either unit', () => {
		expect(compactionThreshold(null, window, defaults)).toBe(100000);
		expect(compactionThreshold('50%', window, defaults)).toBe(65536);
		expect(compactionThreshold(49000, window, defaults)).toBe(49000);
		expect(compactionThreshold('120000', window, defaults)).toBe(100000);
	});
	it('falls back to tokens for unknown windows and ignores invalid overrides', () => {
		expect(compactionThreshold('90%', undefined, defaults)).toBe(80000);
		expect(compactionThreshold(null, window, { context_compaction_token_threshold: 85000 })).toBe(
			85000
		);
		const small = modelWindow('m', [model({ max_model_len: 8192 })], null, []);
		for (const bad of [false, '0%', '101%', '0.5%', -1, null]) {
			expect(compactionThreshold(bad, small, defaults)).toBe(6553);
		}
	});
});

describe('context usage', () => {
	it.each([
		{ prompt_tokens: 60, completion_tokens: 10 },
		{ prompt_eval_count: 60, eval_count: 10 },
		{ input_tokens: 60, output_tokens: 10 },
		{ total_tokens: 70 },
		{ prompt_tokens: 0, completion_tokens: 0, total_tokens: 70 },
		{ prompt_n: 35, cache_n: 25, predicted_n: 10 }
	])('uses one latest report and estimates only new content', (usage) => {
		const history = [
			{ usage: { total_tokens: 50 } },
			{ model: 'm', info: { usage }, content: 'text' }
		];
		expect(measureRequestTokens(history, 'system')).toMatchObject({
			tokens: 70,
			source: 'reported',
			model: 'm'
		});
		expect(measureRequestTokens([...history, { content: 'abcdefgh' }], 'system')).toMatchObject({
			tokens: 76,
			source: 'estimated'
		});
	});
	it('rejects partial counters and prefers the last call to a multi-call total', () => {
		const latest = {
			prompt_tokens: 100,
			completion_tokens: 5,
			input_tokens: 1500,
			output_tokens: 100,
			total_tokens: 1600
		};
		expect(measureRequestTokens([{ usage: latest }], '').tokens).toBe(105);
		for (const usage of [
			{ output_tokens: 90 },
			{ total_tokens: true },
			{ total_tokens: -1 },
			{ total_tokens: 'NaN' }
		]) {
			expect(measureRequestTokens([{ usage, content: 'text' }], '')).toEqual({
				tokens: 5,
				source: 'estimated'
			});
		}
		expect(
			measureRequestTokens([{ usage: { total_tokens: 20, incomplete: true } }], '').source
		).toBe('estimated');
	});
	it('keeps growing during streaming and invalidates reports from before compaction', () => {
		const reply = { content: 'abcd', usage: { total_tokens: 200 } };
		captureUsageCheckpoint(reply);
		reply.content += 'efgh';
		expect(estimateRequestTokens([reply], '')).toBe(201);
		const summary = {
			id: 'id',
			contextSummary: 'abcdefgh',
			content: 'next',
			usage: { total_tokens: 201 }
		};
		expect(measureRequestTokens([reply, summary], '')).toMatchObject({
			tokens: 7,
			source: 'estimated'
		});
	});
	it('handles estimates, typed drafts, model changes and empty or unknown windows', () => {
		const reported = { tokens: 50, source: 'reported', model: 'm' };
		const normal = modelWindow('m', [model({ context_length: 100 })], null, []);
		expect(windowReading(reported, normal, '', '', 80)).toMatchObject({
			estimated: false,
			remaining: 50
		});
		expect(windowReading(reported, normal, '', 'hello', 80)).toMatchObject({
			estimated: true,
			draft: 5,
			remaining: 45
		});
		expect(windowReading(reported, { ...normal, id: 'new' }, '', '', 80).estimated).toBe(true);
		expect(windowReading(null, undefined, 'system', '  ', 80)).toMatchObject({
			used: 1,
			remaining: null,
			percent: null,
			level: 'normal'
		});
	});
	it('warns at the configured threshold and keeps the true overage visible', () => {
		const target = modelWindow('m', [model({ context_length: 100 })], null, []);
		const read = (tokens: number) =>
			windowReading({ tokens, source: 'reported' }, target, '', '', 65);
		expect(read(64).level).toBe('normal');
		expect(read(65).level).toBe('warning');
		expect(read(100).level).toBe('full');
		expect(read(120)).toMatchObject({ remaining: 0, percent: 120, level: 'full' });
		expect([0, 0.1, 99.9, 100, 100.2].map(percentLabel)).toEqual([
			'0%',
			'<1%',
			'99%',
			'100%',
			'>100%'
		]);
	});
	it('preserves every exact warning boundary and clears below it', () => {
		const target = modelWindow('m', [model({ context_length: 1000 })], null, []);
		for (let threshold = 1; threshold <= 100; threshold++) {
			const read = (tokens: number) =>
				windowReading({ tokens, source: 'reported' }, target, '', '', threshold);
			const exact = read(10 * threshold);
			expect(exact.level).toBe(threshold === 100 ? 'full' : 'warning');
			expect(percentLabel(exact.percent)).toBe(threshold + '%');
			expect(read(10 * threshold - 1).level).toBe('normal');
		}
	});
	it('uses safe defaults for missing and corrupt preferences', () => {
		expect(
			contextPreferences({ contextWindowWarning: 101, contextWindowLimits: undefined })
		).toEqual({
			warning: 80,
			draft: true,
			mode: 'percent',
			limits: []
		});
		expect(
			contextPreferences({ contextWindowDisplay: 'hidden', contextWindowDraft: false })
		).toMatchObject({
			mode: 'hidden',
			draft: false
		});
	});
	it('localizes the native UI and allows translation overrides', async () => {
		const i18n = createInstance();
		await i18n.init({
			lng: 'de-DE',
			keySeparator: false,
			resources: { 'de-DE': { translation: { 'contextWindow.warning': 'Alarm' } } }
		});
		expect(contextLabels(i18n)('title')).toBe('Kontextfenster');
		expect(contextLabels(i18n)('warning')).toBe('Alarm');
		await i18n.changeLanguage('en-US');
		expect(contextLabels(i18n)('title')).toBe('Context window');
	});
});
