<script lang="ts">
	import { getContext, type Snippet } from 'svelte';
	import { getAccessToken } from '$lib/stores/session';
	import { chatId } from '$lib/stores';
	import {
		type AutomationChatGroup,
		type ChatListItem,
		loadAutomationChats,
		toggleAutomationGroup
	} from '$lib/stores/chatList';
	import ChevronRight from '$lib/components/icons/ChevronRight.svelte';
	import Spinner from '$lib/components/common/Spinner.svelte';
	import Clock from './icons/Clock.svelte';

	const i18n = getContext<typeof import('$lib/i18n').default>('i18n');

	export let first: ChatListItem;
	export let group: AutomationChatGroup;
	export let chatRow: Snippet<[ChatListItem, string?]>;

	$: members = [first, ...(group.others ?? [])];
	$: current = !group.expanded && members.some((chat) => chat.id === $chatId);
	$: waiting = members.some((chat) => chat.pending_approval);
	$: running = members.some((chat) => chat.active);
	$: labels = group.expanded ? runLabels(members, group.name, $i18n.language) : [];

	function runLabels(chats: ChatListItem[], name: string, locale: string) {
		const options: Intl.DateTimeFormatOptions = {
			month: 'short',
			day: 'numeric',
			hour: 'numeric',
			minute: '2-digit'
		};
		const thisYear = new Date().getFullYear();
		const short = new Intl.DateTimeFormat(locale, options);
		const full = new Intl.DateTimeFormat(locale, { ...options, year: 'numeric' });
		const seen = new Map<string, number>();
		return chats.map((chat) => {
			if (!chat.created_at) return chat.title;
			const date = new Date(chat.created_at * 1000);
			const stamp = (date.getFullYear() === thisYear ? short : full).format(date);
			const label = chat.title === name ? stamp : `${stamp} · ${chat.title}`;
			// A manual rerun or a clock change can give two chats the same local time.
			const occurrence = (seen.get(label) ?? 0) + 1;
			seen.set(label, occurrence);
			return occurrence === 1 ? label : `${label} (${occurrence})`;
		});
	}
</script>

<button
	type="button"
	class="flex w-full items-center gap-2 rounded-xl px-2.5 py-1.5 text-start text-[0.8125rem] transition-colors hover:bg-base-100 dark:hover:bg-base-900 {current
		? 'bg-base-100 dark:bg-base-900'
		: ''}"
	aria-expanded={group.expanded ?? false}
	title={group.name}
	on:click={() => toggleAutomationGroup(getAccessToken(), group)}
>
	<ChevronRight
		className="size-3 shrink-0 text-base-400 transition-transform {group.expanded
			? 'rotate-90'
			: 'rtl:rotate-180'}"
		strokeWidth="2"
	/>
	<Clock className="size-3.5 shrink-0 text-base-500" />
	<span class="sr-only">{$i18n.t('Automation')}</span>
	<span dir="auto" class="min-w-0 flex-1 truncate [text-align:match-parent]">{group.name}</span>
	{#if waiting}
		<span
			class="size-1.5 shrink-0 rounded-full bg-yellow-500"
			role="status"
			aria-label={$i18n.t('Waiting for approval')}
		></span>
	{:else if running}
		<span role="status" aria-label={$i18n.t('Generating…')}><Spinner className="size-3" /></span>
	{:else if group.unread_count > 0}
		<span
			class="size-1.5 shrink-0 rounded-full bg-sky-500"
			role="status"
			aria-label={$i18n.t('Unread')}
		></span>
	{/if}
	<span class="shrink-0 text-xs tabular-nums text-base-500">
		{group.count} <span class="sr-only">{$i18n.t('Chats')}</span>
	</span>
</button>
{#if group.expanded}
	<div
		class="ms-4 border-s border-base-200 ps-1 dark:border-base-800"
		role="list"
		aria-label={group.name}
	>
		{#each members as chat, index (chat.id)}
			<div role="listitem">
				{@render chatRow(chat, labels[index])}
			</div>
		{/each}
		{#if members.length < group.count}
			<button
				type="button"
				class="flex w-full items-center gap-2 rounded-xl px-3 py-1.5 text-xs text-base-500 hover:bg-base-100 dark:hover:bg-base-900"
				disabled={group.loading}
				on:click={() => loadAutomationChats(getAccessToken(), group.id)}
			>
				{#if group.loading}
					<Spinner className="size-3" />{$i18n.t('Loading…')}
				{:else if group.failed}
					{$i18n.t('Retry')}
				{:else}
					{$i18n.t('Show more')}
				{/if}
			</button>
		{/if}
	</div>
{/if}
