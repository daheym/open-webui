<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18n } from 'i18next';
	import { contextLabels } from '$lib/i18n/contextWindow';
	import { percentLabel, type windowReading } from '$lib/utils/contextWindow';
	import ExclamationTriangle from '$lib/components/icons/ExclamationTriangle.svelte';

	export let value: ReturnType<typeof windowReading>;
	const i18n = getContext<Writable<I18n>>('i18n');
	$: label = contextLabels($i18n);
	$: full = value.level === 'full';
	$: over = value.used - (value.capacity ?? 0);
</script>

<div
	data-context-warning={value.level}
	class="mx-1 flex items-center gap-2 rounded-xl px-3 py-2 text-xs {full
		? 'bg-red-50 text-red-800 dark:bg-red-950/60 dark:text-red-200'
		: 'bg-amber-50 text-amber-900 dark:bg-amber-950/60 dark:text-amber-200'}"
>
	<ExclamationTriangle className="size-4 shrink-0" />
	<div class="flex flex-1 flex-wrap items-baseline justify-between gap-x-2 gap-y-0.5">
		<!-- Announce the warning once while the visible token count changes. -->
		<span role="status" class="font-medium">{full ? label('full') : label('warningText')}</span>
		<span class="tabular-nums">
			{value.estimated ? '≈' : ''}{percentLabel(value.percent)} ·
			{over > 0
				? label(over === 1 ? 'oneOver' : 'overLimit', over)
				: label(value.remaining === 1 ? 'oneLeft' : 'left', value.remaining ?? 0)}
		</span>
	</div>
</div>
