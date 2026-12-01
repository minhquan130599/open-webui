import { WEBUI_API_BASE_URL } from '$lib/constants';

export type TelegramAccount = {
	telegram_user_id: string;
	username: string | null;
	display_name: string | null;
	linked_at: number;
	last_seen_at: number | null;
};

/** The user's own bot (the token itself is never sent back). */
export type TelegramBot = {
	bot_id: string;
	username: string;
	name: string;
	delete_after_hours: number | null; // null = keep the chat history
	started: boolean; // the linked Telegram pressed Start in this bot
	error: string;
	error_at: number | null;
	last_ok: number | null;
	created_at: number;
};

export type TelegramMe = {
	available: boolean;
	can_ask: boolean;
	reports: boolean;
	bot: TelegramBot | null;
	delete_choices: number[];
	account: TelegramAccount | null;
};

export type TelegramAdminAccount = Omit<TelegramAccount, 'telegram_user_id' | 'linked_at'> & {
	telegram_user_id: string; // '' when only a bot is set
	linked_at: number | null;
	user_id: string;
	user_name: string;
	user_email: string;
	bot: TelegramBot | null;
};

const request = async (token: string, path: string, method = 'GET', body?: unknown) => {
	const res = await fetch(`${WEBUI_API_BASE_URL}/telegram${path}`, {
		method,
		headers: {
			Accept: 'application/json',
			authorization: `Bearer ${token}`,
			...(body === undefined ? {} : { 'Content-Type': 'application/json' })
		},
		...(body === undefined ? {} : { body: JSON.stringify(body) })
	});
	if (!res.ok) {
		const data = await res.json().catch(() => ({}));
		throw { status: res.status, detail: data?.detail ?? res.statusText };
	}
	return res.json();
};

export const getTelegramMe = (token: string): Promise<TelegramMe> => request(token, '/me');
export const setTelegramBot = (
	token: string,
	botToken: string,
	deleteAfterHours: number | null
): Promise<{ bot: TelegramBot }> =>
	request(token, '/me/bot', 'PUT', { token: botToken, delete_after_hours: deleteAfterHours });
export const setTelegramBotDelete = (token: string, deleteAfterHours: number | null): Promise<{ bot: TelegramBot }> =>
	request(token, '/me/bot', 'PATCH', { delete_after_hours: deleteAfterHours });
export const removeTelegramBot = (token: string) => request(token, '/me/bot', 'DELETE');
export const newTelegramAccountLink = (
	token: string
): Promise<{ code: string; url: string; bot: string; minutes: number }> => request(token, '/me/link', 'POST');
export type TelegramLinkStatus = {
	linked: boolean;
	gone?: boolean;
	// why the link stopped: mail (email sending not configured), send (email not sent), account, expired, locked
	error?: string;
	// Start was pressed: a 6-digit code was emailed and must be entered here
	otp?: boolean;
	email?: string; // masked
	telegram?: { username: string; display_name: string };
	otp_seconds?: number;
	attempts_left?: number;
	account: TelegramAccount | null;
};

export const getTelegramAccountLinkStatus = (token: string, code: string): Promise<TelegramLinkStatus> =>
	request(token, '/me/link/status', 'POST', { code });
export const verifyTelegramAccountLink = (
	token: string,
	code: string,
	otp: string
): Promise<{ status: 'linked' | 'wrong' | 'expired' | 'locked' | 'invalid'; attempts_left?: number; account?: TelegramAccount }> =>
	request(token, '/me/link/verify', 'POST', { code, otp });
export const unlinkTelegramAccount = (token: string) => request(token, '/me', 'DELETE');

export const getTelegramAdminSettings = (token: string): Promise<Record<string, any>> =>
	request(token, '/admin/settings');
export const saveTelegramAdminSettings = (token: string, changes: Record<string, any>): Promise<Record<string, any>> =>
	request(token, '/admin/settings', 'POST', { changes });
export const getTelegramStatus = (token: string): Promise<Record<string, any>> => request(token, '/admin/status');
export const getTelegramAccounts = (token: string): Promise<TelegramAdminAccount[]> =>
	request(token, '/admin/accounts');
export const adminUnlinkTelegram = (token: string, userId: string) =>
	request(token, `/admin/accounts/${userId}`, 'DELETE');
export const adminRemoveTelegramBot = (token: string, userId: string) =>
	request(token, `/admin/bots/${userId}`, 'DELETE');
