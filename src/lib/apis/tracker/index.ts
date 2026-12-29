import { WEBUI_API_BASE_URL } from '$lib/constants';

export type TrackerWorkItem = {
	id: string;
	ten: string;
	phu_trach: string[];
	phu_trach_ids?: string[]; // owner accounts, when the name matched exactly one person
	phu_trach_links?: Record<string, string>; // owner name -> account, fixed by an @tag or a hand assignment
	trang_thai: 'chua_bat_dau' | 'dang_lam' | 'bi_chan' | 'tam_dung' | 'hoan_thanh';
	tien_do: number | null;
	bat_dau?: string | null; // the day it is said to start
	han: string | null;
	han_gio?: string | null; // time of the deadline (HH:MM) when the message gave one
	vuong_mac: string | null;
	chi_tiet?: string[]; // short points (from imported files) and the latest report: result, next step, helpers
	chua_giao?: boolean; // asked for in a file but nobody has taken it on yet
	nhom?: string | null; // role / team it was given to ("AM", "Cả nhóm")
	ben_ngoai?: string[]; // owners outside the company (a customer, a partner)
	doi_nhom?: string[]; // owners that are a team nobody is declared for yet ("AM", "SOC")
	nguon: string[];
	ma?: string | null; // the code people gave the work, as written (several items may share a project's code)
	ma_viec?: string | null; // the code the work goes by, given by people or by K9
	ma_cu?: string[]; // codes it had before: still found
	tao_luc?: string | null; // YYYY-MM-DD
	cap_nhat_luc?: string | null;
	hoan_thanh_luc?: string | null;
};

export type TrackerArchivedItem = TrackerWorkItem & {
	archive_kind: 'dong' | 'huy' | 'xoa'; // closed | cancelled | deleted (not real work, left out of reports)
	archived_at: number; // ns
	archived_by: string;
};

export type TrackerEntry = {
	noi_dung: string;
	ngay?: string | null;
	muc_do?: 'thap' | 'trung_binh' | 'cao';
	phu_trach?: string[];
	han?: string | null;
	nguon: string[];
};

// Work kept out of the progress (and its totals) until a manager adds it or deletes it, or a message assigns it:
// a file's steps not deployed yet, an item read without a source, anything the system would otherwise remove.
export type TrackerPendingItem = TrackerWorkItem & {
	tin_lien_quan: string[]; // its sources: "msg:<id>", and for a file row "file:<id>" / "table:…"
	phu_trach_doc_duoc: string[]; // owners as the AI read them
	ly_do?: string; // why it waits ("Bước dự kiến trong tệp X, chưa triển khai")
	de_nghi_huy?: string; // a message asked to cancel it, on these grounds
	gio_cho?: { msg?: string; dong?: unknown[] }; // hours of a file to approve (no lines: only told)
};

export type TrackerProjectState = {
	tong_quan: string;
	hang_muc: TrackerWorkItem[];
	cho_xac_nhan?: TrackerPendingItem[];
	quyet_dinh: TrackerEntry[];
	rui_ro: TrackerEntry[];
	viec_tiep_theo: TrackerEntry[];
};

export type TrackerState = {
	channel_id: string;
	state: TrackerProjectState | null;
	markdown: string;
	version: number;
	processed_at: number | null; // ns
	pending_count: number;
	processing: boolean;
	next_attempt_at: number | null; // ns, set after a failed run
	last_error: string | null; // admins only
	archive: TrackerArchivedItem[]; // newest first
	can_manage: boolean; // channel owner or admin: may close, cancel and reopen items
	// Changes by hand: who may make them in this channel, whether the viewer may change items (all of them with
	// can_manage or at the 'moi_nguoi' level; at the 'thanh_vien' level a member only the work given to them), and may
	// choose the level.
	edit_level?: EditLevel;
	can_edit?: boolean;
	can_set_level?: boolean;
	// Item id -> its work code (the id time is recorded on) and the minutes recorded in all.
	codes?: Record<string, { id: string; phut: number; ma_nhom: string | null }>;
};

export type EditLevel = 'admin' | 'quan_ly' | 'thanh_vien' | 'moi_nguoi';

// One change made by hand (progress panel or the AI in a private chat), as the log keeps it.
export type TrackerEdit = {
	id: string;
	action: 'sua' | 'sua_cho' | 'them' | 'dong' | 'huy' | 'xoa' | 'mo_lai' | 'duyet_cho' | 'bo_cho' | 'huy_cho';
	item_id: string | null;
	fields: Record<string, unknown>;
	before: Record<string, unknown>;
	item_ref: { ten?: string; nguon?: string[] };
	user_id: string;
	user_name: string;
	via: 'ui' | 'chat';
	// Through the assistant: where the user asked (in the channel or a private chat) and the files the list came from.
	yeu_cau?: { kenh?: boolean; tep?: string[]; chat_id?: string | null };
	day: string;
	created_at: number; // ns
	text: string; // "sửa «Việc A»: hạn 10/12/2026 → 20/12/2026"
	notice_id?: string;
};

export type TrackerItemFields = {
	ten?: string;
	bat_dau?: string | null;
	han?: string | null;
	han_gio?: string | null;
	trang_thai?: TrackerWorkItem['trang_thai'];
	tien_do?: number | null;
	vuong_mac?: string | null;
	ma?: string;
	phu_trach_ids?: string[];
};

export type TrackerItem = {
	id: string;
	source_type: string;
	source_ids: string[];
	period_start: number;
	period_end: number;
	summary: string | null;
	data: { attachments?: string[] } | null;
	created_at?: number; // ns, when the batch was summarized (period_* are the messages' times)
};

const request = async (token: string, path: string, method = 'GET', body?: unknown) => {
	const res = await fetch(`${WEBUI_API_BASE_URL}/tracker${path}`, {
		method,
		headers: {
			Accept: 'application/json',
			authorization: `Bearer ${token}`,
			...(body === undefined ? {} : { 'Content-Type': 'application/json' })
		},
		...(body === undefined ? {} : { body: JSON.stringify(body) })
	});
	if (!res.ok) {
		const body = await res.json().catch(() => ({}));
		throw { status: res.status, detail: body?.detail ?? res.statusText };
	}
	return res.json();
};

// Returns null when the tracker is disabled on the server (404).
export const getTrackerState = async (
	token: string,
	channelId: string
): Promise<TrackerState | null> => {
	try {
		return await request(token, `/channels/${encodeURIComponent(channelId)}`);
	} catch (error: any) {
		if (error?.status === 404) return null;
		throw error;
	}
};

export const refreshTrackerState = async (token: string, channelId: string) =>
	request(token, `/channels/${encodeURIComponent(channelId)}/refresh`, 'POST');

export const getTrackerItems = async (
	token: string,
	channelId: string,
	limit = 30
): Promise<TrackerItem[]> => {
	const start = Math.floor(Date.now() / 1000) - 30 * 86400;
	return request(
		token,
		`/channels/${encodeURIComponent(channelId)}/items?start=${start}&limit=${limit}`
	);
};

const channelPath = (channelId: string) => `/channels/${encodeURIComponent(channelId)}`;

export type FileMark = {
	msg: string;
	ten: string;
	boi: string | null;
	boi_ten: string | null;
	tu: 'nguoi' | 'chat';
	luc: number;
};

export type FileMarks = {
	channel_id: string;
	marks: Record<string, FileMark>;
	pending: string[];
	can_manage: boolean;
};

// The id the tracker knows an attached file by (as media._file_id on the server): its id, or the one in its URL.
export const trackerFileId = (file: { id?: unknown; url?: unknown }): string | null => {
	const id = file?.id;
	if (typeof id === 'string' && id && !/^(https?:|data:)/.test(id)) return id;
	return String(file?.url ?? '').match(/\/files\/([0-9a-fA-F-]{36})/)?.[1] ?? null;
};

// Files marked as reference material (no task updates), and files being read again after an unmark.
export const getFileMarks = async (token: string, channelId: string): Promise<FileMarks> =>
	request(token, `${channelPath(channelId)}/file-marks`);

export const setFileMark = async (
	token: string,
	channelId: string,
	fileId: string,
	messageId: string,
	skip: boolean
): Promise<FileMarks> =>
	request(token, `${channelPath(channelId)}/files/${encodeURIComponent(fileId)}/mark`, 'POST', {
		message_id: messageId,
		skip
	});

// Close ('dong'), cancel ('huy') or delete ('xoa') work items, as the channel's edit level allows.
export const archiveTrackerItems = async (
	token: string,
	channelId: string,
	ids: string[],
	kind: 'dong' | 'huy' | 'xoa'
): Promise<{ archived: number }> =>
	request(token, `${channelPath(channelId)}/items/archive`, 'POST', { ids, kind });

export const closeDoneTrackerItems = async (
	token: string,
	channelId: string
): Promise<{ archived: number }> =>
	request(token, `${channelPath(channelId)}/items/close-done`, 'POST');

export const reopenTrackerItem = async (token: string, channelId: string, itemId: string) =>
	request(token, `${channelPath(channelId)}/items/${encodeURIComponent(itemId)}/reopen`, 'POST');

export const confirmPendingTrackerItem = async (
	token: string,
	channelId: string,
	itemId: string
): Promise<{ status: boolean; id: string }> =>
	request(token, `${channelPath(channelId)}/pending/${encodeURIComponent(itemId)}/confirm`, 'POST');

// Confirm a message's request to cancel: archived as cancelled, as cancelling by hand.
export const cancelPendingTrackerItem = async (token: string, channelId: string, itemId: string) =>
	request(token, `${channelPath(channelId)}/pending/${encodeURIComponent(itemId)}/cancel`, 'POST');

export const deletePendingTrackerItem = async (token: string, channelId: string, itemId: string) =>
	request(token, `${channelPath(channelId)}/pending/${encodeURIComponent(itemId)}`, 'DELETE');

// Add several waiting items to the progress (confirm) or delete them, at once.
export const resolvePendingTrackerItems = async (
	token: string,
	channelId: string,
	ids: string[],
	confirm: boolean
): Promise<{ status: boolean; count: number }> =>
	request(token, `${channelPath(channelId)}/pending/resolve`, 'POST', { ids, confirm });

// Set (YYYY-MM-DD) or clear (null) the due date of an open or waiting item by hand.
export const setTrackerItemDue = async (
	token: string,
	channelId: string,
	itemId: string,
	han: string | null
): Promise<{ status: boolean; cho_duyet?: string | null }> =>
	request(token, `${channelPath(channelId)}/items/${encodeURIComponent(itemId)}/due`, 'POST', { han });

// Change only the fields given; logged, announced in the channel, kept when the tracker reads the channel again.
export const editTrackerItem = async (
	token: string,
	channelId: string,
	itemId: string,
	fields: TrackerItemFields
): Promise<{ status: boolean; edit: TrackerEdit | null; cho_duyet?: string | null }> => // cho_duyet: the new due date waits for a manager
	request(token, `${channelPath(channelId)}/items/${encodeURIComponent(itemId)}/edit`, 'POST', fields);

export const addTrackerItem = async (
	token: string,
	channelId: string,
	fields: TrackerItemFields & { ten: string; chi_tiet?: string[] }
): Promise<{ status: boolean; id: string; edit: TrackerEdit }> =>
	request(token, `${channelPath(channelId)}/items`, 'POST', fields);

// The channel's changes by hand, newest first (itemId: one item's).
export const getTrackerEdits = async (token: string, channelId: string, itemId?: string): Promise<TrackerEdit[]> =>
	request(
		token,
		`${channelPath(channelId)}/edits${itemId ? `?item_id=${encodeURIComponent(itemId)}` : ''}`
	);

export const setTrackerEditSettings = async (
	token: string,
	channelId: string,
	settings: { quyen_sua?: EditLevel | null; thong_bao_sua?: boolean }
): Promise<{ quyen_sua: EditLevel | null; thong_bao_sua: boolean; edit_level: EditLevel }> =>
	request(token, `${channelPath(channelId)}/edit-settings`, 'POST', settings);

// Who may change the progress by hand in channels that did not choose (admins; '' = the server's default).
export const getEditLevel = async (
	token: string
): Promise<{ edit_level: EditLevel | ''; server_default: EditLevel }> => request(token, '/edit-level');

export const setEditLevel = async (
	token: string,
	edit_level: EditLevel | ''
): Promise<{ edit_level: EditLevel | ''; server_default: EditLevel }> =>
	request(token, '/edit-level', 'POST', { edit_level });

export type WorkBucket = 'overdue' | 'today' | 'week' | 'later' | 'no_due' | 'done';

export type MyWorkItem = {
	channel_id: string;
	channel_name: string;
	id: string;
	ten: string;
	phu_trach: string[];
	owner_ids: string[];
	trang_thai: string;
	tien_do: number | null;
	han: string | null;
	vuong_mac: string | null;
	cap_nhat_luc: string | null;
	bucket: WorkBucket;
	days_left: number | null;
	channel_owner_id: string | null;
	can_manage: boolean; // channel owner or admin: may complete & close or cancel
};

export type MyWork = {
	user: { id: string; name: string };
	today: string;
	items: MyWorkItem[];
	can_view_team: boolean;
};

export type TeamMember = {
	id: string;
	name: string;
	email: string;
	counts: Record<WorkBucket, number>;
};

export type Team = {
	channels: { id: string; name: string }[];
	people: TeamMember[];
	unassigned: number;
};

export type ReminderSettings = {
	enable: boolean;
	time: string;
	day_before: boolean;
	last_run?: string | null;
	timezone?: string;
};

// Open work items of the user, or of a member of a channel the viewer owns (admins: anyone).
export const getMyWork = async (token: string, userId?: string): Promise<MyWork> =>
	request(token, `/my-work${userId ? `?user_id=${encodeURIComponent(userId)}` : ''}`);

export const getTeam = async (token: string): Promise<Team> => request(token, '/team');

export const getReminderSettings = async (token: string): Promise<ReminderSettings> =>
	request(token, '/reminders/settings');

export const updateReminderSettings = async (
	token: string,
	settings: ReminderSettings
): Promise<ReminderSettings> =>
	request(token, '/reminders/settings', 'POST', {
		enable: settings.enable,
		time: settings.time,
		day_before: settings.day_before
	});

export const sendRemindersNow = async (token: string): Promise<{ created: number }> =>
	request(token, '/reminders/send', 'POST');

export type BoardChannel = { id: string; name: string; can_manage: boolean };

export type Board = {
	mode: 'mine' | 'team';
	today: string;
	can_view_team: boolean;
	channels: BoardChannel[];
	people: Record<string, { name: string; email: string }>;
	items: MyWorkItem[];
};

// "My work" page: items grouped by channel, for the viewer ('mine') or the channels they manage ('team').
export const getBoard = async (token: string, mode: 'mine' | 'team'): Promise<Board> =>
	request(token, `/board?mode=${mode}`);

// Members of a project channel for the tracker: owner, managers (team leads), roles / teams, people left out of work
// given to everyone, aliases of names that do not match an account.
export type ChannelTeamMember = {
	id: string;
	name: string;
	email: string;
	is_owner: boolean;
	is_manager: boolean;
	is_admin: boolean;
	left: boolean; // account disabled or deleted
	left_out: boolean; // marked "not given work meant for everyone"
	left_out_auto: boolean; // admins, the owner and managers always are
};
export type TeamRole = { key: string; ten: string; ids: string[]; nguoi: string[]; sua_tay: boolean };
export type ChannelTeam = {
	members: ChannelTeamMember[];
	roles: TeamRole[];
	aliases: { ten: string; user_id: string; user: string }[];
	can_manage: boolean;
	can_change_owner: boolean;
};

export const getChannelTeam = async (token: string, channelId: string): Promise<ChannelTeam> =>
	request(token, `${channelPath(channelId)}/team`);

export const setChannelRoles = async (
	token: string,
	channelId: string,
	roles: { ten: string; ids: string[] }[]
) => request(token, `${channelPath(channelId)}/roles`, 'POST', { roles });

export const setChannelLeftOut = async (token: string, channelId: string, ids: string[]) =>
	request(token, `${channelPath(channelId)}/left-out`, 'POST', { ids });

export const setChannelManager = async (
	token: string,
	channelId: string,
	userId: string,
	manager: boolean
) => request(token, `${channelPath(channelId)}/managers`, 'POST', { user_id: userId, manager });

export const transferChannelOwner = async (token: string, channelId: string, userId: string) =>
	request(token, `${channelPath(channelId)}/owner`, 'POST', { user_id: userId });

export const assignTrackerItem = async (
	token: string,
	channelId: string,
	itemId: string,
	userIds: string[],
	remember?: string | null
) =>
	request(
		token,
		`${channelPath(channelId)}/items/${encodeURIComponent(itemId)}/assign`,
		'POST',
		{ user_ids: userIds, remember: remember ?? null }
	);

export const deleteChannelAlias = async (token: string, channelId: string, name: string) =>
	request(token, `${channelPath(channelId)}/aliases/${encodeURIComponent(name)}`, 'DELETE');

// One piece of work in the register of codes: it keeps its code and its recorded time whatever happens to the item.
export type WorkCode = {
	id: string;
	channel_id: string;
	ma: string;
	goc: 'nguoi_dung' | 'k9'; // given by people | by K9
	ma_khac: string[]; // other codes that lead to it
	ma_nhom: string | null; // a code several items share
	item_id: string | null;
	// open | waiting for approval | closed | cancelled | deleted | not matched to an item (after a new summary)
	tinh_trang: 'mo' | 'cho_duyet' | 'dong' | 'huy' | 'xoa' | 'chua_gan';
	ten: string;
	han: string | null;
	trang_thai: string | null;
	phut: number; // minutes recorded in all
};

export type TimeEntry = {
	id: string;
	channel_id: string;
	code_id: string;
	user_id: string;
	ngay: string; // YYYY-MM-DD
	phut: number;
	ghi_chu: string;
	nguoi_nhap: string; // who recorded it (a manager may record for a member)
	da_sua: boolean;
	tep?: string | null; // the file the line was read from
};

export type Timesheet = {
	start: string;
	end: string;
	today: string;
	user_id: string;
	codes: WorkCode[];
	entries: TimeEntry[];
	// One project's timesheet
	channel_id?: string;
	can_manage?: boolean;
	sees_all?: boolean; // reads everyone's time here (managers, and who reads all timesheets)
	project_code?: string | null;
	members?: { id: string; name: string }[];
	former?: { id: string; name: string }[];
	// The viewer's own, in every project
	channels?: { id: string; name: string }[];
	week?: TimesheetWeek | null; // null: no weekly hours are asked of the viewer
};

// The hours a week asks for, in minutes. le: a public holiday.
export type TimesheetWeek = {
	tuan: string; // its Monday
	can: number;
	da: number;
	thieu: number; // up to today
	ngay: { ngay: string; can: number; da: number; le: boolean; thieu: number }[];
};

const period = (start?: string, end?: string) =>
	start && end ? `?start=${encodeURIComponent(start)}&end=${encodeURIComponent(end)}` : '';

// The current week when no period is given. Managers get everyone's entries, a member their own.
export const getTimesheet = async (
	token: string,
	channelId: string,
	start?: string,
	end?: string
): Promise<Timesheet> => request(token, `${channelPath(channelId)}/timesheet${period(start, end)}`);

export const getMyTimesheet = async (
	token: string,
	start?: string,
	end?: string
): Promise<Timesheet> => request(token, `/timesheet/mine${period(start, end)}`);

export type TimesheetWeekSettings = {
	enable: boolean;
	hours: number;
	when: 'fri' | 'mon'; // Friday, for that week | Monday, for the week before
	time: string;
	channels: string[]; // empty: every project
	known: { id: string; name: string }[];
};

export const getTimesheetWeekSettings = async (token: string): Promise<TimesheetWeekSettings> =>
	request(token, '/timesheet/week-settings');

export const updateTimesheetWeekSettings = async (
	token: string,
	{ enable, hours, when, time, channels }: TimesheetWeekSettings
): Promise<TimesheetWeekSettings> =>
	request(token, '/timesheet/week-settings', 'POST', { enable, hours, when, time, channels });

export type TimesheetWeekPreview = {
	tuan: string;
	so_nguoi: number;
	thieu: (TimesheetWeek & { user_id: string; ten: string; email: string; tat_email: boolean })[];
};

export const previewTimesheetWeek = async (token: string): Promise<TimesheetWeekPreview> =>
	request(token, '/timesheet/week-preview');

export const testTimesheetWeek = async (token: string): Promise<{ email: string }> =>
	request(token, '/timesheet/week-test', 'POST');

// One person's overdue work under the SLA: missed (khong_dat), or still being reminded of (dang_nhac).
export type SlaLine = {
	id: string;
	channel_id: string;
	kenh: string;
	ma: string | null;
	ten: string;
	user_id: string;
	nguoi: string;
	han: string;
	han_cuoi: string; // the last working day to finish it
	email: { moc: number; ngay: string }[];
	loi: { moc: number; ngay: string; ly_do: string } | null;
	vi_pham_ngay: string | null;
	tinh_trang: 'chua_hoan_thanh' | 'hoan_thanh' | 'da_huy';
	hoan_thanh_luc: string | null;
	mien_tru: { boi: string; ten: string; luc: number; ly_do: string } | null;
	can_exempt: boolean;
	thieu_email: boolean;
	xong_truoc: boolean;
};

export type SlaView = {
	thang: string; // YYYY-MM
	today: string;
	enable: boolean;
	start: string | null;
	can_run: boolean;
	khong_dat: SlaLine[];
	dang_nhac: SlaLine[];
	khong_tinh: { channel_id: string; kenh: string; ten: string; han: string; phu_trach: string[] }[];
	theo_nguoi: {
		user_id: string;
		nguoi: string;
		khong_dat: number;
		mien_tru: number;
		chua_hoan_thanh: number;
	}[];
};

export const getSla = async (token: string, month?: string): Promise<SlaView> =>
	request(token, `/sla${month ? `?month=${encodeURIComponent(month)}` : ''}`);

// An empty reason takes the exemption back.
export const exemptSla = async (token: string, id: string, reason: string) =>
	request(token, `/sla/${encodeURIComponent(id)}/exempt`, 'POST', { ly_do: reason });

// The month's report as an Excel file, as far as the viewer may see.
export const getSlaFile = async (token: string, month?: string): Promise<Blob> => {
	const res = await fetch(
		`${WEBUI_API_BASE_URL}/tracker/sla/report${month ? `?month=${encodeURIComponent(month)}` : ''}`,
		{ headers: { authorization: `Bearer ${token}` } }
	);
	if (!res.ok) throw await res.json().catch(() => ({ detail: res.statusText }));
	return await res.blob();
};

// A report to be emailed on a day the viewer asked Knight for.
export type SlaSend = {
	id: string;
	lich: string;
	thang: string; // 'previous' | 'current' | YYYY-MM
	den: string[];
	dang_bat: boolean;
	lan_toi: number | null; // ns
	loi: string | null;
};

export const getSlaSends = async (token: string): Promise<SlaSend[]> =>
	request(token, '/sla/sends');

export const cancelSlaSend = async (token: string, id: string) =>
	request(token, `/sla/sends/${encodeURIComponent(id)}`, 'DELETE');

export type SlaSettings = {
	enable: boolean;
	start: string | null;
	time: string;
	channels: string[]; // empty: every project
	known: { id: string; name: string }[];
};

export const getSlaSettings = async (token: string): Promise<SlaSettings> =>
	request(token, '/sla/settings');

export const updateSlaSettings = async (
	token: string,
	{ enable, start, time, channels }: SlaSettings
): Promise<SlaSettings> =>
	request(token, '/sla/settings', 'POST', { enable, start, time, channels });

export const runSlaNow = async (
	token: string
): Promise<{ sent: number; failed: number; skipped: number; missed: number }> =>
	request(token, '/sla/run', 'POST');

export type WorkField =
	'ten' | 'trang_thai' | 'tien_do' | 'bat_dau' | 'han' | 'vuong_mac' | 'phu_trach';
// One step of a work item's story: a message of the channel ('tin'), a change by hand ('sua'), or a change whose
// source is not known ('khac').
export type WorkStep = {
	id: string;
	loai: 'tin' | 'sua' | 'khac';
	ngay: string | null;
	gio: string;
	nguoi?: string | null;
	qua?: string | null; // 'chat': asked of the assistant; 'tracker': by the system
	tao: boolean; // the work was made here
	trung?: boolean; // the same work written down again, and merged
	thay_doi: { truong: WorkField; truoc: any; sau: any }[];
	noi_dung: string;
	con_nua?: boolean; // the message is longer
	tin?: string; // message id
	tra_loi?: string | null; // the message it replies to in a thread
	tep: { id: string; ten: string; dong: { bang: string; muc: string }[] }[];
};
export type WorkHistory = {
	channel_id: string;
	channel_name: string;
	today: string;
	user_id: string;
	can_manage: boolean;
	sees_all: boolean;
	item: Pick<
		TrackerWorkItem,
		'id' | 'ten' | 'trang_thai' | 'tien_do' | 'bat_dau' | 'han' | 'vuong_mac' | 'phu_trach'
	>;
	code: WorkCode | null;
	can_log: boolean;
	lam_tu: string | null; // the earliest day anyone recorded time on it
	buoc: WorkStep[]; // oldest first
	gia_tri: Partial<Record<WorkField, { buoc: string | null; ngay?: string | null }>>;
	entries: TimeEntry[];
	names: Record<string, string>;
};

export const getWorkHistory = async (
	token: string,
	channelId: string,
	itemId: string
): Promise<WorkHistory> =>
	request(token, `${channelPath(channelId)}/items/${encodeURIComponent(itemId)}/history`);

export const addTimeEntry = async (
	token: string,
	channelId: string,
	entry: { code_id: string; ngay: string; phut: number; ghi_chu?: string; user_id?: string }
): Promise<TimeEntry> => request(token, `${channelPath(channelId)}/timesheet`, 'POST', entry);

export const editTimeEntry = async (
	token: string,
	channelId: string,
	entryId: string,
	fields: { code_id?: string; ngay?: string; phut?: number; ghi_chu?: string }
): Promise<TimeEntry> =>
	request(token, `${channelPath(channelId)}/timesheet/${encodeURIComponent(entryId)}`, 'PUT', fields);

export const deleteTimeEntry = async (token: string, channelId: string, entryId: string) =>
	request(token, `${channelPath(channelId)}/timesheet/${encodeURIComponent(entryId)}`, 'DELETE');

// A manager says which open item a code that lost its work is.
export const bindWorkCode = async (token: string, channelId: string, codeId: string, itemId: string) =>
	request(token, `${channelPath(channelId)}/codes/${encodeURIComponent(codeId)}/bind`, 'POST', {
		item_id: itemId
	});

export const setProjectCode = async (token: string, channelId: string, ma: string) =>
	request(token, `${channelPath(channelId)}/project-code`, 'POST', { ma });
