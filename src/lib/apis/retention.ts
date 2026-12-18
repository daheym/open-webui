import { WEBUI_API_BASE_URL } from '$lib/constants';
import { getAccessToken } from '$lib/stores/session';

export type Policy = {
	enabled: boolean;
	cleanup_files: boolean;
	include_archived: boolean;
	protect_pinned: boolean;
	protect_knowledge: boolean;
	dry_run: boolean;
	catch_up: boolean;
	retention_days: number;
	timezone: string;
	schedule: string;
};
export type Job = {
	id: string;
	mode: string;
	status: string;
	started: number;
	finished: number | null;
	policy: Policy;
	report: Record<string, number | Record<string, number>>;
};
export type Status = {
	force_dry_run: boolean;
	last_attempt: number | null;
	last_success: number | null;
	next_run: number | null;
	active: string | null;
	latest: Job | null;
	outstanding: number;
	exhausted: number;
	errors: Record<string, number>[];
};

async function request<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
	const token = getAccessToken();
	const response = await fetch(`${WEBUI_API_BASE_URL}/${path}`, {
		method,
		cache: 'no-store',
		credentials: 'include',
		headers: {
			'Content-Type': 'application/json',
			...(token && { Authorization: `Bearer ${token}` })
		},
		body: JSON.stringify(body)
	});
	if (!response.ok) throw new Error(String(response.status));
	return response.json();
}

export function retention<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
	return request<T>(`admin/data-retention/${path}`, method, body);
}

type ChatProtection = { protected: boolean; pinned: boolean };
const chatPath = (id: string) => `chats/${encodeURIComponent(id)}/retention-protection`;

export const getChatProtection = (id: string) => request<ChatProtection>(chatPath(id));
export const setChatProtection = (id: string, enabled: boolean) =>
	request<ChatProtection>(chatPath(id), 'PUT', { protected: enabled });
