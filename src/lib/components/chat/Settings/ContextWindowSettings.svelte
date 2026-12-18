<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18n } from 'i18next';
	import { settings } from '$lib/stores';
	import { contextLabels } from '$lib/i18n/contextWindow';
	import { contextPreferences, displayModes, type ContextSettings } from '$lib/utils/contextWindow';
	import SettingsSelect from '$lib/components/common/SettingsSelect.svelte';
	import Switch from '$lib/components/common/Switch.svelte';
	import UserSettingRow from './UserSettingRow.svelte';
	import UserSettingSection from './UserSettingSection.svelte';

	export let saveSettings: (value: ContextSettings) => Promise<void>;
	const i18n = getContext<Writable<I18n>>('i18n');
	$: label = contextLabels($i18n);
	$: preferences = contextPreferences($settings);
	$: warning = preferences.warning;
	let saving = false;

	async function save(change: ContextSettings) {
		saving = true;
		try {
			await saveSettings(change);
		} catch {
			// The settings modal reports the error and keeps the previous server values.
			preferences = contextPreferences($settings);
		} finally {
			saving = false;
		}
	}
</script>

<UserSettingSection title={label('title')}>
	<UserSettingRow label={label('display')} let:labelId>
		<SettingsSelect
			id={labelId + '-control'}
			className="max-w-[45vw]"
			disabled={saving}
			value={preferences.mode}
			on:change={(event) => {
				const mode = displayModes.find(
					(mode) => mode === (event.target as HTMLSelectElement).value
				);
				if (mode) save({ contextWindowDisplay: mode });
			}}
		>
			{#each displayModes as mode}
				<option value={mode}>{label(mode)}</option>
			{/each}
		</SettingsSelect>
	</UserSettingRow>
	{#if preferences.mode !== 'hidden'}
		<UserSettingRow label={label('warning')} description={label('warningNote')} let:labelId>
			<div class="flex items-center gap-2">
				<input
					id={labelId + '-control'}
					type="range"
					class="w-24 max-w-[25vw] accent-base-800 dark:accent-base-200"
					min="1"
					max="100"
					step="1"
					disabled={saving}
					bind:value={warning}
					aria-valuetext={warning + '%'}
					on:change={() => save({ contextWindowWarning: warning })}
				/>
				<span class="w-9 text-end text-xs tabular-nums">{warning}%</span>
			</div>
		</UserSettingRow>
		<UserSettingRow label={label('draft')} description={label('draftNote')} let:labelId>
			<Switch
				ariaLabelledbyId={labelId}
				disabled={saving}
				state={preferences.draft}
				on:change={(event) => save({ contextWindowDraft: event.detail })}
			/>
		</UserSettingRow>
	{/if}
</UserSettingSection>
