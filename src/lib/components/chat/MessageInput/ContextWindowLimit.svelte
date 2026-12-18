<script lang="ts">
	import { getContext, tick } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18n } from 'i18next';
	import { toast } from 'svelte-sonner';
	import { settings } from '$lib/stores';
	import { getAccessToken } from '$lib/stores/session';
	import { updateUserSettings } from '$lib/apis/users';
	import { contextLabels } from '$lib/i18n/contextWindow';
	import { contextPreferences, tokenLimit, type ModelWindow } from '$lib/utils/contextWindow';

	export let model: ModelWindow;
	const i18n = getContext<Writable<I18n>>('i18n');
	$: label = contextLabels($i18n);

	let editing = false;
	let saving = false;
	let field: HTMLInputElement;
	let toggle: HTMLButtonElement;
	let value: number | undefined;

	async function edit() {
		value = model.capacity ?? undefined;
		editing = true;
		await tick();
		field?.focus();
		field?.select();
	}

	async function cancel() {
		editing = false;
		await tick();
		toggle?.focus();
	}

	async function apply(tokens: number | null) {
		if (saving) return;
		const limits = contextPreferences($settings).limits.filter(({ id }) => id !== model.id);
		if (tokens) limits.push({ id: model.id, tokens });
		saving = true;
		try {
			const saved = await updateUserSettings(getAccessToken(), {
				ui: { contextWindowLimits: limits }
			});
			if (!Array.isArray(saved?.ui?.contextWindowLimits)) throw new Error();
			settings.update((current) => ({
				...current,
				contextWindowLimits: saved.ui.contextWindowLimits
			}));
			await cancel();
		} catch {
			toast.error(label('saveError'));
		} finally {
			saving = false;
		}
	}
</script>

{#if editing}
	<div class="mt-2 border-t border-base-100 pt-2 dark:border-base-800">
		<div class="flex items-center gap-1">
			<input
				bind:this={field}
				bind:value
				type="number"
				min="1"
				max={Number.MAX_SAFE_INTEGER}
				step="1"
				inputmode="numeric"
				aria-label={label('custom')}
				aria-invalid={!tokenLimit(value)}
				class="h-8 w-0 flex-1 rounded-lg border border-base-200 bg-transparent px-2 text-sm tabular-nums focus:border-blue-500 dark:border-base-700"
				disabled={saving}
				on:keydown={(event) => {
					if (event.key === 'Enter' && !event.isComposing) {
						event.preventDefault();
						if (tokenLimit(value)) apply(value!);
					}
				}}
			/>
			<button
				type="button"
				class="h-8 rounded-lg px-2 hover:bg-base-100 dark:hover:bg-base-800"
				disabled={saving}
				on:click={cancel}>{label('cancel')}</button
			>
			<button
				type="button"
				class="h-8 rounded-lg bg-base-900 px-2 text-base-0 disabled:opacity-50 dark:bg-base-100 dark:text-base-900"
				disabled={saving || !tokenLimit(value)}
				on:click={() => apply(value!)}>{label('apply')}</button
			>
		</div>
		<p class="mt-1 text-[0.6875rem] leading-4 text-base-500 dark:text-base-400">
			{tokenLimit(value) ? label('limitHelp') : label('limitError')}
		</p>
		{#if model.override}
			<button
				type="button"
				class="mt-1 py-1 underline underline-offset-2"
				disabled={saving}
				on:click={() => apply(null)}
				>{label('automatic')}{model.detected
					? ' (' + model.detected.toLocaleString($i18n.language) + ')'
					: ''}</button
			>
		{/if}
	</div>
{:else}
	<button
		type="button"
		bind:this={toggle}
		class="mt-1 py-1 text-base-600 underline-offset-2 hover:underline dark:text-base-300"
		on:click={edit}>{model.override ? label('editLimit') : label('setLimit')}</button
	>
{/if}
