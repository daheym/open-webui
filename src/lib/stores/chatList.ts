import { get, readonly, writable } from 'svelte/store';
import { getChatList, getPinnedChatList } from '$lib/apis/chats';
import { getActiveFolders, type ActiveFolder } from '$lib/apis/folders';
import { getActivity, type ActivityItem, type ActivityView } from '$lib/apis/activity';
import { markFolderChatsDirty, updateFolderChatLists } from './folderStates';
import { renameChatTabs } from './chatViewStates';

export type AutomationChatGroup = {
	id: string;
	name: string;
	count: number;
	unread_count: number;
	// The first chat is already in the main list. Load the rest on demand.
	others?: ChatListItem[];
	expanded?: boolean;
	page?: number;
	loading?: boolean;
	failed?: boolean;
};

export type ChatListItem = {
	id: string;
	title?: string;
	created_at?: number;
	updated_at?: number;
	last_read_at?: number | null;
	active?: boolean;
	retention_protected?: boolean;
	pending_approval?: boolean;
	automation_group?: AutomationChatGroup;
	[key: string]: unknown;
};

const chatsStore = writable<ChatListItem[] | null>(null);
const pinnedChatsStore = writable<ChatListItem[]>([]);

export const chats = readonly(chatsStore);
export const pinnedChats = readonly(pinnedChatsStore);

// What happened lately in the places the user can open, for the new-chat landing.
// Null until the first load, so the landing can wait for it.
const activityStore = writable<ActivityItem[] | null>(null);
export const activity = readonly(activityStore);
// More chats wait for approval than the list has room for.
const activityMoreWaitingStore = writable(false);
export const activityMoreWaiting = readonly(activityMoreWaitingStore);

export const ACTIVITY_LIMIT = 5;
// How many the landing on screen has room for, which every refresh then asks for.
let activityLimit = ACTIVITY_LIMIT;

// Which activity the landing shows; remembered per browser, as the sidebar's chat list view is.
const activityViewStore = writable<ActivityView>({
	show: '',
	actor: '',
	sort: '',
	...(() => {
		try {
			return JSON.parse(localStorage.getItem('home-activity-view') ?? '{}');
		} catch {
			return {};
		}
	})()
});
export const activityView = readonly(activityViewStore);

export const refreshActivity = async (token: string = '', limit = activityLimit) => {
	activityLimit = limit;
	const result = await getActivity(token, limit, get(activityViewStore)).catch(() => ({
		items: [],
		more_waiting: false
	}));
	activityStore.set(result.items);
	activityMoreWaitingStore.set(result.more_waiting);
};

export const setActivityView = async (token: string, patch: Partial<ActivityView>) => {
	activityViewStore.update((view) => ({ ...view, ...patch }));
	try {
		localStorage.setItem('home-activity-view', JSON.stringify(get(activityViewStore)));
	} catch {
		// Not remembered, but the list still updates.
	}
	return refreshActivity(token);
};

// Folders with something running, waiting or left open, for the same landing.
const activeFoldersStore = writable<ActiveFolder[]>([]);
export const activeFolders = readonly(activeFoldersStore);

export const refreshActiveFolders = async (token: string = '') => {
	activeFoldersStore.set(await getActiveFolders(token).catch(() => []));
};

// How the sidebar's chat list is filtered and sorted; remembered per browser.
export type ChatListView = {
	status: 'active' | 'archived' | 'all';
	sortBy: 'updated_at' | 'created_at';
	groupBy: 'none' | 'automation';
};

const chatListViewStore = writable<ChatListView>({
	status: 'active',
	sortBy: 'updated_at',
	groupBy: 'none',
	...(() => {
		try {
			return JSON.parse(localStorage.getItem('sidebar-chat-list-view') ?? '{}');
		} catch {
			return {};
		}
	})()
});
export const chatListView = readonly(chatListViewStore);

export const setChatListView = async (token: string, patch: Partial<ChatListView>) => {
	chatListViewStore.update((view) => ({ ...view, ...patch }));
	try {
		localStorage.setItem('sidebar-chat-list-view', JSON.stringify(get(chatListViewStore)));
	} catch {
		// Not remembered, but the list still updates.
	}
	return refreshChatList(token);
};

let currentPage = 1;
let paginationReady = false;
let requestGeneration = 0;
export let allLoaded = false;
let loadingNextPage = false;

type RefreshChatListOptions = {
	refreshPinned?: boolean;
	clearPinned?: boolean;
};

type ChatListResult = {
	accepted: boolean;
	allLoaded: boolean;
};

export const chatRowKey = (chat: ChatListItem) =>
	chat.automation_group ? `automation-${chat.automation_group.id}` : `chat-${chat.id}`;

export const visibleGroupChats = (chat: ChatListItem) =>
	chat.automation_group?.expanded ? [chat, ...(chat.automation_group.others ?? [])] : [chat];

const updateGroup = (id: string, patch: Partial<AutomationChatGroup>) => {
	chatsStore.update(
		(rows) =>
			rows?.map((row) =>
				row.automation_group?.id === id
					? { ...row, automation_group: { ...row.automation_group, ...patch } }
					: row
			) ?? null
	);
};

const GROUP_PAGE_SIZE = 10;

export const loadAutomationChats = async (token: string, id: string) => {
	const current = () => get(chatsStore)?.find((row) => row.automation_group?.id === id);
	const group = current()?.automation_group;
	if (!group || group.loading) return;

	const generation = requestGeneration;
	const page = (group.page ?? 0) + 1;
	updateGroup(id, { loading: true, failed: false });
	try {
		const result: ChatListItem[] = await getChatList(token, page, false, false, {
			...get(chatListViewStore),
			automationId: id,
			limit: GROUP_PAGE_SIZE
		});
		const first = current();
		if (generation !== requestGeneration || !first?.automation_group) return;

		const others = first.automation_group.others ?? [];
		const seen = new Set([first.id, ...others.map((chat) => chat.id)]);
		const next = [...others, ...result.filter((chat) => !seen.has(chat.id))];
		updateGroup(id, {
			others: next,
			page,
			loading: false,
			count: result.length < GROUP_PAGE_SIZE ? next.length + 1 : first.automation_group.count
		});
	} catch {
		if (generation === requestGeneration) updateGroup(id, { loading: false, failed: true });
	}
};

export const toggleAutomationGroup = (token: string, group: AutomationChatGroup) => {
	updateGroup(group.id, { expanded: !group.expanded });
	if (!group.expanded && !group.page) void loadAutomationChats(token, group.id);
};

export const refreshChatList = async (
	token: string = '',
	options: RefreshChatListOptions = {}
): Promise<ChatListResult> => {
	const generation = ++requestGeneration;
	paginationReady = false;
	loadingNextPage = false;

	const [nextChats, nextPinnedChats] = await Promise.all([
		getChatList(token, 1, false, false, get(chatListViewStore)) as Promise<ChatListItem[]>,
		options.refreshPinned && !options.clearPinned
			? (getPinnedChatList(token) as Promise<ChatListItem[]>)
			: Promise.resolve(undefined as ChatListItem[] | undefined)
	]);

	if (generation !== requestGeneration) {
		return { accepted: false, allLoaded };
	}

	currentPage = 1;
	allLoaded = nextChats.length === 0;
	const expanded = new Set(
		get(chatsStore)?.flatMap(({ automation_group }) =>
			automation_group?.expanded ? [automation_group.id] : []
		)
	);
	chatsStore.set(nextChats);
	for (const { automation_group } of nextChats) {
		if (automation_group && expanded.has(automation_group.id)) {
			toggleAutomationGroup(token, automation_group);
		}
	}

	if (options.clearPinned) {
		pinnedChatsStore.set([]);
	} else if (options.refreshPinned) {
		pinnedChatsStore.set(nextPinnedChats ?? []);
	}

	paginationReady = true;
	return { accepted: true, allLoaded };
};

// Folder states are updated even when no folder component is mounted.
type FolderRefreshHandler = (folderId?: string | null, chat?: ChatListItem | null) => unknown;
const folderRefreshHandlers = new Set<FolderRefreshHandler>();

export const registerFolderRefreshHandler = (handler: FolderRefreshHandler) => {
	folderRefreshHandlers.add(handler);
	return () => {
		folderRefreshHandlers.delete(handler);
	};
};

export const refreshFolderChatLists = async (
	folderId?: string | null,
	chat?: ChatListItem | null
) => {
	if (folderId !== null) {
		if (folderId && chat) updateFolderChatLists(chat, folderId);
		else markFolderChatsDirty(folderId);
	}
	await Promise.all([...folderRefreshHandlers].map((handler) => handler(folderId, chat)));
};

// Folder lists and open tabs keep their own copy of a chat's title.
export const setChatTitle = (id: string, title: string) => {
	updateFolderChatLists({ id, title });
	renameChatTabs(id, title);
};

const unread = (chat: ChatListItem) => Number((chat.updated_at ?? 0) > (chat.last_read_at ?? 0));

// Keep loaded runs in sync with the same live events as standalone chats. The unread
// total also includes runs on pages that haven't been opened yet.
const updateListedChats = (apply: (chat: ChatListItem) => ChatListItem, markAllRead = false) => {
	chatsStore.update(
		(rows) =>
			rows?.map((row) => {
				const group = row.automation_group;
				if (!group) return apply(row);
				let count = group.unread_count;
				const update = (chat: ChatListItem) => {
					const next = apply(chat);
					count += unread(next) - unread(chat);
					return next;
				};
				const first = update(row);
				const others = group.others?.map(update);
				return {
					...first,
					automation_group: { ...group, others, unread_count: markAllRead ? 0 : count }
				};
			}) ?? null
	);
	pinnedChatsStore.update((items) => items.map(apply));
};

// Protection does not change order or membership. Keep the current page and scroll position.
export const setChatRetentionProtected = (id: string, enabled: boolean) => {
	const patch = { id, retention_protected: enabled };
	updateListedChats((chat) => (chat.id === id ? { ...chat, ...patch } : chat));
	updateFolderChatLists(patch);
};

export const refreshSidebar = async (token: string = '') => {
	await Promise.all([
		refreshChatList(token, { refreshPinned: true }),
		refreshFolderChatLists(null),
		refreshFolderChatLists()
	]);
};

export const loadNextChatListPage = async (token: string = ''): Promise<ChatListResult> => {
	if (!paginationReady || allLoaded || loadingNextPage) {
		return { accepted: false, allLoaded };
	}

	const generation = requestGeneration;
	const nextPage = currentPage + 1;
	loadingNextPage = true;

	try {
		const nextChats = (await getChatList(
			token,
			nextPage,
			false,
			false,
			get(chatListViewStore)
		)) as ChatListItem[];

		if (generation !== requestGeneration) {
			return { accepted: false, allLoaded };
		}

		allLoaded = nextChats.length === 0;
		currentPage = nextPage;

		const existingIds = new Set((get(chatsStore) ?? []).map(chatRowKey));
		const uniqueChats = nextChats.filter((chat) => !existingIds.has(chatRowKey(chat)));
		chatsStore.set([...(get(chatsStore) ?? []), ...uniqueChats]);

		return { accepted: true, allLoaded };
	} finally {
		loadingNextPage = false;
	}
};

export const setChatActive = (
	chatId: string,
	active: boolean,
	pendingApproval = false
): boolean => {
	let found = false;
	const updateChat = (chat: ChatListItem) => {
		if (chat.id !== chatId) {
			return chat;
		}
		found = true;
		return { ...chat, active, pending_approval: pendingApproval };
	};

	updateListedChats(updateChat);
	return found;
};

export const setChatReadAt = (chatId: string, lastReadAt: number): boolean => {
	let found = false;
	const updateChat = (chat: ChatListItem) => {
		if (chat.id !== chatId) {
			return chat;
		}
		found = true;
		return { ...chat, last_read_at: lastReadAt };
	};

	updateListedChats(updateChat);
	return found;
};

export const setAllChatsRead = () => {
	updateListedChats((chat) => ({ ...chat, last_read_at: chat.updated_at }), true);
};

export const resetChatListState = () => {
	requestGeneration += 1;
	currentPage = 1;
	paginationReady = false;
	allLoaded = false;
	loadingNextPage = false;
	chatsStore.set(null);
	pinnedChatsStore.set([]);
};
