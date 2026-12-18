<script lang="ts">
	import { getContext, onMount } from 'svelte';
	import { retentionLabel } from '$lib/i18n/retention';
	import { toast } from 'svelte-sonner';
	import { retention, type Job, type Policy, type Status } from '$lib/apis/retention';
	import AdminSettingRow from './AdminSettingRow.svelte';
	import AdminSettingSection from './AdminSettingSection.svelte';
	import Switch from '$lib/components/common/Switch.svelte';
	import ConfirmDialog from '$lib/components/common/ConfirmDialog.svelte';

	const i18n: typeof import('$lib/i18n').default = getContext('i18n');
	const toggles = [
		'enabled',
		'cleanup_files',
		'include_archived',
		'protect_pinned',
		'protect_knowledge',
		'dry_run',
		'catch_up'
	] as const;
	const periods = [7, 14, 30, 60, 90, 180, 365];
	const timestamps = ['last_attempt', 'last_success', 'next_run'] as const;
	const metrics = [
		'scanned',
		'expired',
		'eligible_chats',
		'locked',
		'pinned',
		'knowledge',
		'shared',
		'eligible_files',
		'eligible_vectors',
		'estimated_bytes',
		'deleted_chats',
		'deleted_files',
		'deleted_vectors',
		'reclaimed_bytes',
		'retries',
		'duration_ms'
	] as const;
	let policy: Policy;
	let saved: Policy;
	let status: Status;
	let history: Job[] = [];
	let page = 1;
	let historyOpen = false;
	let pending = false;
	let failed = false;
	let time = '';
	let period = 30;
	let confirming = false;
	let action: 'save' | 'cleanup' = 'save';
	const date = (stamp: number | null) => (stamp ? new Date(stamp * 1000).toLocaleString() : '—');
	const input = 'rounded-lg bg-base-100 dark:bg-base-800 px-2 py-1 text-xs max-w-full';
	const button =
		'rounded-lg border border-base-200 dark:border-base-700 px-3 py-1.5 text-xs hover:bg-base-100 dark:hover:bg-base-800 disabled:opacity-40';
	$: dirty = policy && JSON.stringify(policy) !== JSON.stringify(saved);
	$: busy = pending || !!status?.active;
	$: if (time && policy) {
		const [hour, minute] = time.split(':').map(Number);
		const schedule = `${minute} ${hour} * * *`;
		if (policy.schedule !== schedule) policy.schedule = schedule;
	}
	async function refresh() {
		status = await retention<Status>('status');
		if (historyOpen) history = await retention<Job[]>(`history?page=${page}`);
		failed = false;
	}
	async function load() {
		try {
			saved = await retention<Policy>('config');
			policy = { ...saved };
			period = periods.includes(policy.retention_days) ? policy.retention_days : 0;
			const [min, hour] = policy.schedule.split(' ');
			time = hour.padStart(2, '0') + ':' + min.padStart(2, '0');
			await refresh();
		} catch {
			failed = true;
		}
	}
	onMount(() => {
		load();
		const timer = setInterval(() => {
			if (!pending && policy) refresh().catch(() => (failed = true));
		}, 5000);
		return () => clearInterval(timer);
	});
	async function submit(mode: 'save' | 'cleanup' | 'preview' | 'dry_run', confirm = false) {
		if (mode === 'cleanup' || (mode === 'save' && !policy.dry_run)) {
			if (!confirm) {
				action = mode;
				confirming = true;
				return;
			}
		}
		pending = true;
		try {
			if (mode === 'save') {
				saved = await retention<Policy>('config', 'PUT', { ...policy, confirm });
				policy = { ...saved };
				toast.success($i18n.t('Settings saved successfully!'));
			} else {
				await retention<Job>(
					mode === 'preview' ? 'preview' : 'run',
					'POST',
					mode === 'preview' ? {} : { mode, confirm }
				);
				page = 1;
			}
			await refresh();
		} catch (e) {
			toast.error(
				retentionLabel(
					$i18n,
					e instanceof Error && e.message === '429'
						? 'throttle'
						: e instanceof Error && e.message === '422'
							? 'invalid'
							: 'error'
				)
			);
		} finally {
			pending = false;
		}
	}
	function changePage(next: number) {
		page = next;
		refresh().catch(() => (failed = true));
	}
</script>

<ConfirmDialog
	bind:show={confirming}
	primaryAction="cancel"
	title={retentionLabel($i18n, 'confirm')}
	message={retentionLabel($i18n, action === 'save' ? 'warnSave' : 'warnRun')}
	on:confirm={() => submit(action, true)}
/>
<AdminSettingSection first title={retentionLabel($i18n, 'title')}>
	{#if failed}
		<p role="alert" class="text-xs text-red-500">{retentionLabel($i18n, 'error')}</p>
		<button class={button} type="button" on:click={load}>{$i18n.t('Retry')}</button>
	{/if}
	{#if policy}
		<p class="text-xs text-base-500 dark:text-base-400">{retentionLabel($i18n, 'description')}</p>
		{#if status?.force_dry_run}
			<p class="text-xs font-medium">{retentionLabel($i18n, 'forced')}</p>
		{/if}
		<form class="flex flex-col gap-2" on:submit|preventDefault={() => submit('save')}>
			{#each toggles as key}
				<AdminSettingRow
					let:labelId
					label={retentionLabel($i18n, key)}
					description={key === 'protect_pinned' ? retentionLabel($i18n, 'pin_hint') : ''}
				>
					<Switch
						ariaLabelledbyId={labelId}
						bind:state={policy[key]}
						disabled={busy || (key === 'dry_run' && status?.force_dry_run !== false)}
					/>
				</AdminSettingRow>
			{/each}
			<AdminSettingRow let:labelId label={retentionLabel($i18n, 'days')}>
				<select
					id={labelId + '-control'}
					class={input}
					bind:value={period}
					on:change={(event) => {
						const days = Number(event.currentTarget.value);
						if (days) policy.retention_days = days;
					}}
				>
					{#each periods as days}<option value={days}>{days}</option>{/each}
					<option value={0}>{$i18n.t('Custom')}</option>
				</select>
				{#if !period}<input
						aria-label={retentionLabel($i18n, 'days')}
						class={input}
						type="number"
						min="1"
						max="36500"
						step="1"
						required
						bind:value={policy.retention_days}
					/>{/if}
			</AdminSettingRow>
			<AdminSettingRow let:labelId label={retentionLabel($i18n, 'time')}>
				<input id={labelId + '-control'} type="time" required class={input} bind:value={time} />
			</AdminSettingRow>
			<AdminSettingRow let:labelId label={retentionLabel($i18n, 'zone')}>
				<input
					id={labelId + '-control'}
					required
					maxlength="100"
					class={input}
					bind:value={policy.timezone}
				/>
			</AdminSettingRow>
			<div class="flex flex-wrap gap-2">
				<button class={button + ' font-medium'} disabled={busy || !dirty} type="submit"
					>{$i18n.t('Save')}</button
				>
				<button
					class={button}
					disabled={busy || dirty}
					type="button"
					on:click={() => submit('preview')}>{retentionLabel($i18n, 'preview')}</button
				>
				<button
					class={button}
					disabled={busy || dirty}
					type="button"
					on:click={() => submit('dry_run')}>{retentionLabel($i18n, 'test')}</button
				>
				<button
					class={button + ' text-red-600 dark:text-red-400'}
					disabled={busy || dirty || saved.dry_run}
					type="button"
					on:click={() => submit('cleanup')}>{retentionLabel($i18n, 'run')}</button
				>
			</div>
		</form>
	{/if}
	{#if status}
		<div class="rounded-xl bg-base-50 dark:bg-base-900 p-3 text-xs" aria-live="polite">
			<dl class="grid grid-cols-2 gap-1">
				{#each timestamps as key}
					<dt>{retentionLabel($i18n, key)}</dt>
					<dd class="text-end">{date(status[key])}</dd>
				{/each}
				<dt>{retentionLabel($i18n, 'status')}</dt>
				<dd class="text-end">{status.latest?.status ?? '—'}</dd>
				<dt>{retentionLabel($i18n, 'outstanding')}</dt>
				<dd class="text-end">{status.outstanding} / {status.exhausted}</dd>
				{#if status.latest}
					{#each metrics as key}
						<dt>{retentionLabel($i18n, key)}</dt>
						<dd class="text-end">{status.latest.report[key]}</dd>
					{/each}
				{/if}
			</dl>
			{#if status.latest}
				{#each Object.entries(status.latest.report.skipped) as [reason, count]}
					<p>{retentionLabel($i18n, 'skipped')} · {reason} ({count})</p>
				{/each}
			{/if}
			{#each status.errors as errors}
				<p class="text-red-600 dark:text-red-400">
					{retentionLabel($i18n, 'errors')} · {JSON.stringify(errors)}
				</p>
			{/each}
		</div>
		<button
			type="button"
			class={button}
			aria-expanded={historyOpen}
			on:click={() => {
				historyOpen = !historyOpen;
				if (historyOpen) changePage(1);
			}}>{retentionLabel($i18n, 'history')}</button
		>
		{#if historyOpen}
			{#each history as job}
				<details class="text-xs">
					<summary class="cursor-pointer">{date(job.started)} · {job.mode} · {job.status}</summary>
					<pre class="whitespace-pre-wrap break-all">{JSON.stringify(job, null, 2)}</pre>
				</details>
			{/each}
			<div class="flex gap-2">
				<button
					class={button}
					type="button"
					disabled={page === 1}
					on:click={() => changePage(page - 1)}>{$i18n.t('Previous')}</button
				>
				<button
					class={button}
					type="button"
					disabled={history.length < 10 || page >= 10}
					on:click={() => changePage(page + 1)}>{$i18n.t('Next')}</button
				>
			</div>
		{/if}
	{/if}
</AdminSettingSection>
