<script lang="ts">
	import { getContext } from 'svelte';
	import { v4 as uuid } from 'uuid';
	import { toast } from 'svelte-sonner';
	import { getChatProtection, setChatProtection } from '$lib/apis/retention';
	import { setChatRetentionProtected } from '$lib/stores/chatList';
	import { retentionLabel } from '$lib/i18n/retention';
	import Tooltip from '$lib/components/common/Tooltip.svelte';
	import Spinner from '$lib/components/common/Spinner.svelte';
	import LockClosed from '$lib/components/icons/LockClosed.svelte';
	import Pin from '$lib/components/layout/Sidebar/icons/Pin.svelte';
	import PinSlash from '$lib/components/layout/Sidebar/icons/PinSlash.svelte';

	const i18n: typeof import('$lib/i18n').default = getContext('i18n');
	const hintId = `chat-protection-${uuid()}`;
	export let chatId: string;
	export let onPin: (() => Promise<void>) | undefined = undefined;

	// Dropdown content mounts only while the menu is open. Never guess which
	// action to offer from a stale chat or while the owner check is pending.
	$: status = getChatProtection(chatId);
	let saving = false;
	const button =
		'flex items-center gap-2 rounded-xl px-2 text-[0.8125rem] h-[1.6875rem] max-md:min-h-9 cursor-pointer hover:bg-base-100 dark:hover:bg-base-900 whitespace-nowrap disabled:opacity-50';

	async function change(id: string, enabled: boolean) {
		if (saving) return;
		saving = true;
		try {
			const saved = await setChatProtection(id, enabled);
			// A quick reopen can reverse the dropdown's exit transition and reuse this instance.
			if (chatId === id) status = Promise.resolve(saved);
			setChatRetentionProtected(id, saved.protected);
			toast.success(retentionLabel($i18n, saved.protected ? 'chat_locked' : 'chat_unlocked'));
		} catch {
			toast.error(retentionLabel($i18n, 'chat_lock_error'));
		} finally {
			saving = false;
		}
	}
</script>

<div class="flex items-center gap-1 min-h-[1.6875rem] max-md:min-h-9">
	{#await status}
		<div class="px-2"><Spinner className="size-3.5" /></div>
	{:then state}
		{#if onPin}
			<button type="button" role="menuitem" class="{button} grow" on:click={onPin}>
				{#if state.pinned}
					<PinSlash className="size-3.5" />
					{$i18n.t('Unpin')}
				{:else}
					<Pin className="size-3.5" />
					{$i18n.t('Pin')}
				{/if}
			</button>
			<span class="h-4 w-px bg-base-200 dark:bg-base-700" aria-hidden="true"></span>
		{/if}
		{@const hint = retentionLabel($i18n, state.protected ? 'chat_unlock_hint' : 'chat_lock_hint')}
		<span id={hintId} hidden>{hint}</span>
		<Tooltip content={hint} placement="right" className={onPin ? 'flex' : 'flex w-full'}>
			<button
				type="button"
				role="menuitem"
				aria-describedby={hintId}
				class="{button} w-full"
				disabled={saving}
				on:click={() => change(chatId, !state.protected)}
			>
				{#if state.protected}
					<LockClosed
						className="size-3.5 text-emerald-700 dark:text-emerald-400"
						strokeWidth="1.8"
					/>
					{retentionLabel($i18n, 'chat_unlock')}
				{:else}
					<svg
						class="size-3.5"
						aria-hidden="true"
						fill="none"
						stroke="currentColor"
						stroke-width="1.5"
						viewBox="0 0 24 24"
					>
						<rect x="4.5" y="10.5" width="15" height="11" rx="2.25" />
						<path d="M7.5 10.5V6.75a4.5 4.5 0 0 1 9 0" stroke-linecap="round" />
					</svg>
					{retentionLabel($i18n, 'chat_lock')}
				{/if}
			</button>
		</Tooltip>
	{:catch}
		<span class="px-2 text-xs text-base-500" role="status"
			>{retentionLabel($i18n, 'chat_lock_unavailable')}</span
		>
	{/await}
</div>
