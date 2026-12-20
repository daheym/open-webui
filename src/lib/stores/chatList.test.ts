import { get } from 'svelte/store';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { getChatList } from '$lib/apis/chats';
import {
	chats,
	loadAutomationChats,
	loadNextChatListPage,
	refreshChatList,
	resetChatListState,
	setAllChatsRead,
	setChatActive,
	setChatListView,
	setChatReadAt,
	setChatRetentionProtected,
	toggleAutomationGroup,
	visibleGroupChats
} from './chatList';

vi.mock('$lib/apis/chats', () => ({ getChatList: vi.fn() }));
vi.mock('$lib/apis/folders', () => ({}));
vi.mock('$lib/apis/activity', () => ({}));
vi.mock('./folderStates', () => ({ updateFolderChatLists: vi.fn() }));
vi.mock('./chatViewStates', () => ({}));

const list = vi.mocked(getChatList);
const runs = Array.from({ length: 11 }, (_, i) => ({ id: String(i), updated_at: 20 - i }));
const header = {
	...runs[0],
	automation_group: { id: 'daily', name: 'Report', count: runs.length, unread_count: runs.length }
};
const group = () => get(chats)![0].automation_group!;
const visible = () => get(chats)!.flatMap(visibleGroupChats);

afterEach(() => {
	resetChatListState();
	list.mockReset();
});

describe('sidebar automation groups', () => {
	it('pages within the group separately from the main list and updates individual chats', async () => {
		list.mockResolvedValueOnce([header]).mockResolvedValueOnce(runs.slice(0, 10));
		await setChatListView('token', { groupBy: 'automation', status: 'all', sortBy: 'created_at' });
		expect(list).toHaveBeenCalledTimes(1);
		toggleAutomationGroup('token', group());
		await vi.waitFor(() => expect(visible()).toHaveLength(10));
		expect(list).toHaveBeenLastCalledWith(
			'token',
			1,
			false,
			false,
			expect.objectContaining({
				automationId: 'daily',
				status: 'all',
				sortBy: 'created_at',
				limit: 10
			})
		);
		list.mockResolvedValueOnce(runs.slice(10));
		await loadAutomationChats('token', 'daily');
		expect(visible().map((row) => row.id)).toEqual(runs.map((row) => row.id));
		setChatRetentionProtected('10', true);
		expect(setChatActive('10', true)).toBe(true);
		expect(visible()[10]).toMatchObject({ active: true, retention_protected: true });
		expect(setChatReadAt('10', 100)).toBe(true);
		setChatReadAt('10', 100);
		expect(group().unread_count).toBe(10);
		setAllChatsRead();
		expect(group().unread_count).toBe(0);
		expect(visible()[10].last_read_at).toBe(10);
		toggleAutomationGroup('token', group());
		list.mockResolvedValueOnce([{ ...header, id: 'newer' }, { id: 'manual' }]);
		await loadNextChatListPage('token');
		expect(visible().map((row) => row.id)).toEqual(['0', 'manual']);
	});

	it('can retry loading runs and keeps the group open when a new chat takes the lead', async () => {
		list.mockResolvedValueOnce([header]).mockRejectedValueOnce(new Error('offline'));
		await refreshChatList();
		toggleAutomationGroup('', group());
		await vi.waitFor(() => expect(group().failed).toBe(true));
		list.mockResolvedValueOnce(runs.slice(0, 10));
		await loadAutomationChats('', group().id);
		expect(group().failed).toBe(false);
		const latest = { id: 'latest' };
		list
			.mockResolvedValueOnce([{ ...header, ...latest }])
			.mockResolvedValueOnce([latest, ...runs.slice(0, 9)]);
		await refreshChatList();
		await vi.waitFor(() => expect(visible()).toHaveLength(10));
		expect(visible()[0].id).toBe('latest');
	});

	it('ignores a late response from a previous view', async () => {
		let resolve!: (rows: typeof runs) => void;
		list
			.mockResolvedValueOnce([header])
			.mockReturnValueOnce(new Promise((done) => (resolve = done)));
		await refreshChatList();
		const pending = loadAutomationChats('', group().id);
		list.mockResolvedValueOnce([header]);
		await setChatListView('', { status: 'archived' });
		resolve(runs);
		await pending;
		expect(group().others).toBeUndefined();
	});
});
