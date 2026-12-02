import { WEBUI_API_BASE_URL } from '$lib/constants';

export type RemindTarget = {
	channel_id: string;
	mode: 'all' | 'pick' | 'roles';
	user_ids: string[];
	roles: string[];
};

export type RemindTiming = {
	frequency: 'once' | 'daily' | 'weekly' | 'monthly';
	date: string;
	weekdays: number[];
	month_day: number;
	times: string[];
	skip_holidays: boolean;
};

export type RemindConfig = {
	targets: RemindTarget[];
	people: string[];
	groups: string[];
	include_admins: boolean;
	copy_me: boolean;
	title: string;
	body: string;
	with_due: boolean;
	timing: RemindTiming;
	via: { notify: boolean; email: boolean; telegram: boolean };
};

export type RemindSchedule = {
	id: string;
	user_id: string;
	name: string;
	enabled: boolean;
	config: RemindConfig;
	next_run_at: number | null;
	last_run_at: number | null;
	last_result: Record<string, any> | null;
	when: string;
	channel_names: string[];
	owner: { id: string; name: string; email: string };
};

export type RemindAccess = {
	enabled: boolean;
	can_create: boolean;
	is_admin: boolean;
	email: boolean;
	telegram: boolean;
	telegram_ready: boolean;
	telegram_why: string;
	max_schedules: number;
	max_recipients: number;
	max_sends_per_day: number;
};

export type RemindMember = {
	id: string;
	name: string;
	email: string;
	is_admin: boolean;
	is_owner: boolean;
	is_manager: boolean;
	telegram: boolean;
};

export type RemindChannel = {
	id: string;
	name: string;
	members: RemindMember[];
	roles: { key: string; name: string; ids: string[] }[];
};

export type RemindPreview = {
	people: { id: string; name: string; channels: string[]; telegram: boolean }[];
	total: number;
	telegram_linked: number;
	next_run_at: number | null;
	when: string;
	sample: { name: string; channels: string[]; title: string; text: string; telegram: string; email: string } | null;
};

const request = async (token: string, path: string, method = 'GET', body?: unknown) => {
	const res = await fetch(`${WEBUI_API_BASE_URL}/reminders${path}`, {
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

export const getRemindAccess = (token: string): Promise<RemindAccess> => request(token, '/access');
export const getRemindChannels = (token: string): Promise<{ id: string; name: string; members: number }[]> =>
	request(token, '/channels');
export const getRemindChannel = (token: string, id: string): Promise<RemindChannel> => request(token, `/channels/${id}`);
export const getRemindChannelViews = (token: string, ids: string[]): Promise<RemindChannel[]> =>
	request(token, '/channels/views', 'POST', { ids });
export const searchRemindPeople = (token: string, query: string): Promise<{ id: string; name: string; email: string }[]> =>
	request(token, `/people?query=${encodeURIComponent(query)}`);
export const getRemindGroups = (token: string): Promise<{ id: string; name: string; members: number | null }[]> =>
	request(token, '/groups');
export const getRemindSchedules = (token: string): Promise<RemindSchedule[]> => request(token, '/schedules');
export const createRemindSchedule = (token: string, form: { name: string; enabled: boolean; config: RemindConfig }) =>
	request(token, '/schedules', 'POST', form) as Promise<RemindSchedule>;
export const updateRemindSchedule = (token: string, id: string, form: { name: string; enabled: boolean; config: RemindConfig }) =>
	request(token, `/schedules/${id}`, 'PUT', form) as Promise<RemindSchedule>;
export const deleteRemindSchedule = (token: string, id: string) => request(token, `/schedules/${id}`, 'DELETE');
export const testRemindSchedule = (token: string, id: string): Promise<Record<string, any>> =>
	request(token, `/schedules/${id}/test`, 'POST');
export const previewRemind = (token: string, config: RemindConfig): Promise<RemindPreview> =>
	request(token, '/preview', 'POST', { config });
export const getRemindReceived = (token: string): Promise<{
	schedules: {
		id: string;
		title: string;
		body: string;
		when: string;
		next_run_at: number | null;
		owner: { name: string };
		channel_names: string[];
		via: { notify: boolean; email: boolean; telegram: boolean };
		with_due: boolean;
		whole_channel: boolean;
	}[];
	recent: { id: string; title: string; sent_at: number; via: string[]; test: boolean }[];
	prefs: { email: boolean; telegram: boolean; email_address: string; telegram_ready: boolean; telegram_why: string };
}> => request(token, '/received');

export const getRemindAdminSettings = (token: string): Promise<Record<string, any>> => request(token, '/admin/settings');
export const saveRemindAdminSettings = (token: string, changes: Record<string, any>): Promise<Record<string, any>> =>
	request(token, '/admin/settings', 'POST', { changes });
export const getRemindAdminSchedules = (token: string): Promise<RemindSchedule[]> => request(token, '/admin/schedules');
export const setRemindScheduleEnabled = (token: string, id: string, enabled: boolean): Promise<RemindSchedule> =>
	request(token, `/admin/schedules/${id}/enabled`, 'POST', { enabled });
