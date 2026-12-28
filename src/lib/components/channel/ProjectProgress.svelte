<script lang="ts">
	import { getContext, onDestroy, onMount, tick } from 'svelte';
	import { flip } from 'svelte/animate';
	import { fly, slide } from 'svelte/transition';
	import { toast } from 'svelte-sonner';
	import dayjs from 'dayjs';

	import { user } from '$lib/stores';
	import {
		archiveTrackerItems,
		assignTrackerItem,
		closeDoneTrackerItems,
		cancelPendingTrackerItem,
		confirmPendingTrackerItem,
		deletePendingTrackerItem,
		getChannelTeam,
		type ChannelTeam as ChannelTeamData,
		getTrackerItems,
		getTrackerState,
		refreshTrackerState,
		reopenTrackerItem,
		resolvePendingTrackerItems,
		setTrackerItemDue,
		type TrackerItem,
		type TrackerPendingItem,
		type TrackerState,
		type TrackerWorkItem
	} from '$lib/apis/tracker';

	import ConfirmDialog from '../common/ConfirmDialog.svelte';
	import ItemEditModal from './ProjectProgress/ItemEditModal.svelte';
	import EditLogModal from './ProjectProgress/EditLogModal.svelte';
	import WorkTimeModal from './ProjectProgress/WorkTimeModal.svelte';
	import WorkDetailModal from './ProjectProgress/WorkDetailModal.svelte';
	import { STATUS } from './ProjectProgress/status';
	import TimesheetPanel from './ProjectProgress/TimesheetPanel.svelte';
	import { longDuration } from './ProjectProgress/timesheet';
	import Spinner from '../common/Spinner.svelte';
	import Tooltip from '../common/Tooltip.svelte';
	import XMark from '../icons/XMark.svelte';
	import ArrowPath from '../icons/ArrowPath.svelte';
	import EllipsisHorizontal from '../icons/EllipsisHorizontal.svelte';

	const i18n: any = getContext('i18n');

	export let channel;
	export let onClose = () => {};
	// Opens the message a source points to ("msg:<id>").
	export let onSource = (messageId: string) => {};

	const POLL_MS = 20_000;

	type Filter =
		| 'all'
		| 'mine'
		| 'overdue'
		| 'blocked'
		| 'active'
		| 'done'
		| 'unassigned'
		| 'waiting';

	let tracker: TrackerState | null = null;
	let items: TrackerItem[] = [];
	let loading = true;
	let refreshing = false;
	let timer: ReturnType<typeof setInterval> | null = null;

	// Open sections, grouping and "hide completed" are a per-browser view preference.
	const VIEW_KEY = 'projectProgressView.v2';
	const readView = () => {
		try {
			return JSON.parse(localStorage.getItem(VIEW_KEY) ?? '{}');
		} catch {
			return {};
		}
	};
	let expanded: Record<string, boolean> = readView().expanded ?? {};
	let hideCompleted: boolean = readView().hideCompleted ?? false;
	// 'task': one list; 'person': the same items grouped by owner.
	let groupBy: 'task' | 'person' = readView().groupBy ?? 'task';
	// The work itself, or the time recorded on it.
	let tab: 'progress' | 'timesheet' = readView().tab === 'timesheet' ? 'timesheet' : 'progress';
	let timeFor: string | null = null;
	// The work whose window (its changes and its time) is open, by its id; read again after each change.
	let detailFor: string | null = null;
	let detailVersion = 0;
	// Order of the list: as the tracker keeps it, or by deadline, last update, first seen, name or progress.
	type SortBy = 'default' | 'due' | 'updated' | 'created' | 'name' | 'progress';
	const SORTS: [SortBy, string][] = [
		['default', 'Default order'],
		['due', 'Deadline (soonest first)'],
		['updated', 'Last updated (newest first)'],
		['created', 'Created (newest first)'],
		['name', 'Name (A–Z)'],
		['progress', 'Progress (lowest first)']
	];
	let sortBy: SortBy = SORTS.some(([v]) => v === readView().sortBy) ? readView().sortBy : 'default';
	$: try {
		localStorage.setItem(VIEW_KEY, JSON.stringify({ expanded, hideCompleted, groupBy, sortBy, tab }));
	} catch {}

	const GROUPS: ['task' | 'person', string][] = [
		['task', 'By task'],
		['person', 'By person']
	];
	// The view menu of the list shares menuFor with the items' menus, so one opens at a time.
	const LIST_MENU = '__list__';
	const menuTitle = 'px-2.5 pb-1 pt-1.5 text-[0.6875rem] text-gray-500 dark:text-gray-400';
	const menuRow =
		'flex items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-left text-gray-700 hover:bg-gray-50 disabled:opacity-50 dark:text-gray-200 dark:hover:bg-gray-800';

	let filter: Filter = 'all';
	let busy = false;
	let menuFor: string | null = null;
	let menuUp = false;
	// Progress bars grow from zero once per opened channel.
	let barsReady = false;
	// Pending confirmation: cancel or delete one item, or close every completed item.
	let confirm:
		| { kind: 'cancel'; item: TrackerWorkItem }
		| { kind: 'delete'; item: TrackerWorkItem }
		| { kind: 'close-done' }
		| null = null;
	// Changing an item by hand (or adding one: 'new'), and the channel's log of changes by hand.
	let editFor: TrackerWorkItem | 'new' | null = null;
	let showEditLog = false;
	let showConfirm = false;
	// Members, roles and aliases of the channel ("Members & roles" section, owner labels, quick assign).
	let team: ChannelTeamData | null = null;
	let assignFor: TrackerWorkItem | null = null;
	let assignIds: string[] = [];
	let assignRemember = true;
	// Due date set by hand (an open item or a waiting one).
	let dueFor: TrackerWorkItem | null = null;
	let dueValue = '';

	const openDue = (item: TrackerWorkItem) => {
		menuFor = null;
		dueFor = item;
		dueValue = item.han ?? '';
	};

	const saveDue = async () => {
		if (!dueFor?.id) return;
		busy = true;
		try {
			const saved = await setTrackerItemDue(
				localStorage.token,
				channel.id,
				dueFor.id,
				dueValue || null
			);
			if (saved?.cho_duyet)
				toast.info(
					$i18n.t('The work is overdue: the new due date waits for a channel manager to approve it.')
				);
			else toast.success($i18n.t('Due date saved'));
			dueFor = null;
			await load();
		} catch (error: any) {
			toast.error(error?.detail ?? `${error}`);
		} finally {
			busy = false;
		}
	};

	const key = (name: string) =>
		(name || '')
			.normalize('NFD')
			.replace(/[\u0300-\u036f]/g, '')
			.replace(/đ/gi, 'd')
			.toLowerCase()
			.replace(/[^a-z0-9]+/g, ' ')
			.trim();

	// Why an owner name cannot be reminded: another company, not a channel member, or an account that left.
	const ownerNote = (
		item: TrackerWorkItem,
		name: string
	): { text: string; className: string } | null => {
		if (item.ben_ngoai?.includes(name))
			return {
				text: $i18n.t('External'),
				className: 'bg-gray-100 text-gray-600 dark:bg-gray-800 dark:text-gray-300'
			};
		if (item.doi_nhom?.includes(name))
			return {
				text: $i18n.t('Team, no members declared'),
				className: 'bg-blue-50 text-blue-700 dark:bg-blue-950/50 dark:text-blue-300'
			};
		if (item.phu_trach_links?.[name]) {
			const linked = team?.members.find((m) => m.id === item.phu_trach_links?.[name]);
			return linked?.left
				? {
						text: $i18n.t('Left'),
						className: 'bg-red-50 text-red-700 dark:bg-red-950/50 dark:text-red-300'
					}
				: null;
		}
		if (!team) return null;
		const member = team.members.find((m) => key(m.name) === key(name));
		if (member?.left)
			return {
				text: $i18n.t('Left'),
				className: 'bg-red-50 text-red-700 dark:bg-red-950/50 dark:text-red-300'
			};
		const aliased = team.aliases.some((a) => a.ten === key(name));
		if (!member && !aliased && !(item.phu_trach_ids?.length === item.phu_trach.length))
			return {
				text: $i18n.t('Not in channel'),
				className: 'bg-amber-50 text-amber-700 dark:bg-amber-950/50 dark:text-amber-300'
			};
		return null;
	};

	// The single owner name that matches no account ("Duy"): offered to remember as an alias when assigning.
	const unlinkedName = (item: TrackerWorkItem | null): string | null => {
		if (!item || !team) return null;
		const names = item.phu_trach.filter(
			(n) =>
				!item.ben_ngoai?.includes(n) &&
				!item.doi_nhom?.includes(n) &&
				!team?.members.some((m) => key(m.name) === key(n))
		);
		return names.length === 1 ? names[0] : null;
	};

	// Two members share this name ("Trà My"): remembering it as one of them would mix them up later.
	const sharedName = (name: string | null): boolean => {
		if (!name || !team) return false;
		const tokens = key(name).split(' ');
		return (
			team.members.filter(
				(m) => key(m.name).split(' ').slice(-tokens.length).join(' ') === tokens.join(' ')
			).length > 1
		);
	};

	const openAssign = (item: TrackerWorkItem) => {
		menuFor = null;
		assignFor = item;
		assignIds = [...(item.phu_trach_ids ?? [])];
		assignRemember = true;
	};

	const saveAssign = async () => {
		if (!assignFor?.id || !assignIds.length) return;
		busy = true;
		try {
			const name = unlinkedName(assignFor);
			const remember = assignRemember && assignIds.length === 1 && !sharedName(name) ? name : null;
			await assignTrackerItem(localStorage.token, channel.id, assignFor.id, assignIds, remember);
			toast.success($i18n.t('Assigned'));
			assignFor = null;
			await load();
		} catch (error: any) {
			toast.error(error?.detail ?? `${error}`);
		} finally {
			busy = false;
		}
	};

	const toggle = (key: string) => {
		expanded = { ...expanded, [key]: !expanded[key] };
		if (key === 'history' && expanded.history) load();
	};

	const RISK: Record<string, { label: string; className: string }> = {
		cao: { label: 'High', className: 'bg-red-50 text-red-700 dark:bg-red-950 dark:text-red-300' },
		trung_binh: {
			label: 'Medium',
			className: 'bg-amber-50 text-amber-700 dark:bg-amber-950 dark:text-amber-300'
		},
		thap: {
			label: 'Low',
			className: 'bg-gray-100 text-gray-600 dark:bg-gray-800 dark:text-gray-300'
		}
	};
	const AVATAR_COLORS = [
		'bg-violet-500',
		'bg-cyan-600',
		'bg-pink-500',
		'bg-orange-500',
		'bg-emerald-600',
		'bg-indigo-500',
		'bg-rose-500',
		'bg-teal-600'
	];
	const avatarColor = (name: string) =>
		AVATAR_COLORS[[...name].reduce((sum, c) => sum + c.charCodeAt(0), 0) % AVATAR_COLORS.length];
	const initial = (name: string) => (name.trim().split(/\s+/).pop() ?? '?').charAt(0).toUpperCase();

	const isDone = (item: TrackerWorkItem) => item.trang_thai === 'hoan_thanh';
	const daysLeft = (item: TrackerWorkItem) =>
		item.han ? dayjs(item.han).startOf('day').diff(dayjs().startOf('day'), 'day') : null;
	const isOverdue = (item: TrackerWorkItem) =>
		!isDone(item) && (daysLeft(item) ?? 0) < 0 && item.han !== null;
	const needsAttention = (item: TrackerWorkItem) => {
		if (isDone(item)) return false;
		const days = daysLeft(item);
		return item.trang_thai === 'bi_chan' || (days !== null && days <= 1);
	};
	const isMine = (item: TrackerWorkItem) =>
		!!$user?.id && (item.phu_trach_ids ?? []).includes($user.id);

	// Tag text and color for the due date: "Overdue 3 days", "Today", "Tomorrow", "5 days left".
	const dueTag = (item: TrackerWorkItem) => {
		const days = daysLeft(item);
		if (days === null || isDone(item)) return null;
		if (days < 0)
			return {
				text: $i18n.t('Overdue {{count}} days', { count: -days }),
				className: 'bg-red-50 text-red-700 dark:bg-red-950 dark:text-red-300'
			};
		if (days <= 1)
			return {
				text: `${days === 0 ? $i18n.t('Today') : $i18n.t('Tomorrow')}${item.han_gio ? ` ${item.han_gio}` : ''}`,
				className: 'bg-amber-50 text-amber-700 dark:bg-amber-950 dark:text-amber-300'
			};
		return {
			text: $i18n.t('{{count}} days left', { count: days }),
			className: 'bg-gray-100 text-gray-600 dark:bg-gray-800 dark:text-gray-300'
		};
	};
	const barColor = (item: TrackerWorkItem) => {
		if (isDone(item)) return 'bg-green-500';
		if (item.trang_thai === 'bi_chan' || isOverdue(item)) return 'bg-red-500';
		const days = daysLeft(item);
		if (days !== null && days <= 1) return 'bg-amber-500';
		return 'bg-blue-500';
	};

	$: all = tracker?.state?.hang_muc ?? [];
	$: open = all.filter((item) => !isDone(item));
	$: completedCount = all.length - open.length;
	$: withProgress = open.filter((item) => item.tien_do !== null && item.tien_do !== undefined);
	$: average = withProgress.length
		? Math.round(
				withProgress.reduce((sum, item) => sum + (item.tien_do ?? 0), 0) / withProgress.length
			)
		: 0;
	$: stats = [
		{
			key: 'active' as Filter,
			label: 'In progress',
			count: open.filter((i) => i.trang_thai === 'dang_lam').length,
			dot: 'bg-blue-500'
		},
		{
			key: 'overdue' as Filter,
			label: 'Overdue',
			count: all.filter(isOverdue).length,
			dot: 'bg-red-500'
		},
		{
			key: 'blocked' as Filter,
			label: 'Blocked',
			count: open.filter((i) => i.trang_thai === 'bi_chan').length,
			dot: 'bg-amber-500'
		},
		{ key: 'done' as Filter, label: 'Done', count: completedCount, dot: 'bg-green-500' }
	];
	$: attention = all
		.filter(needsAttention)
		.sort((a, b) => (daysLeft(a) ?? 99) - (daysLeft(b) ?? 99));

	// Items nobody owns (no person, no team) wait in their own tab, so the main list shows work someone is on.
	const isUnassigned = (item: TrackerWorkItem) => !item.phu_trach?.length;
	$: unassignedCount = all.filter((item) => isUnassigned(item) && !isDone(item)).length;

	// The status filters (overdue, blocked, in progress, done) show every item they count above, owned or not;
	// only the plain list leaves unowned items to their own tab.
	const matches = (item: TrackerWorkItem, current: Filter, hide: boolean) => {
		if (current === 'waiting') return false; // the waiting tab lists the waiting entries, not the progress
		if (current === 'unassigned') return isUnassigned(item) && !isDone(item);
		if (current === 'overdue') return isOverdue(item);
		if (current === 'blocked') return item.trang_thai === 'bi_chan' && !isDone(item);
		if (current === 'active') return item.trang_thai === 'dang_lam';
		if (current === 'done') return isDone(item);
		if (isUnassigned(item)) return false;
		if (current === 'mine') return isMine(item) && (!hide || !isDone(item));
		return !hide || !isDone(item);
	};
	$: lists = [
		// Work someone is on; what nobody owns is counted in its own list.
		{ key: 'all' as Filter, label: 'Assigned', count: listCount('all', all, hideCompleted) },
		{ key: 'mine' as Filter, label: 'Mine', count: listCount('mine', all, hideCompleted) },
		...(unassignedCount || filter === 'unassigned'
			? [
					{
						key: 'unassigned' as Filter,
						label: 'Unassigned',
						count: unassignedCount,
						tone: 'text-amber-700 dark:text-amber-400'
					}
				]
			: []),
		...(waiting.length || filter === 'waiting'
			? [
					{
						key: 'waiting' as Filter,
						label: 'Waiting for review',
						count: waiting.length,
						tone: 'text-violet-700 dark:text-violet-300'
					}
				]
			: [])
	] as { key: Filter; label: string; count: number; tone?: string }[];
	const listCount = (key: Filter, items: TrackerWorkItem[], hide: boolean) =>
		items.filter((item) => matches(item, key, hide)).length;
	// Search: every word typed must be in the item (name, owners, details, blocker, id), accents and case ignored
	// ("hoan thanh" finds "Hoàn thành", "dat" finds "Đạt").
	let query = '';
	const fold = (text: string) =>
		text
			.normalize('NFD')
			.replace(/[̀-ͯ]/g, '')
			.replace(/đ/g, 'd')
			.replace(/Đ/g, 'D')
			.toLowerCase();
	$: queryWords = fold(query).split(/\s+/).filter(Boolean);
	const searchable = (item: {
		id?: string | null;
		ma?: string | null;
		ma_viec?: string | null;
		ma_cu?: string[];
		ten?: string;
		phu_trach?: string[];
		chi_tiet?: string[];
		vuong_mac?: string | null;
		phu_trach_doc_duoc?: string[];
	}) =>
		fold(
			[
				item.id ?? '',
				item.ma_viec ?? '',
				...(item.ma_cu ?? []),
				item.ma ?? '',
				item.ten ?? '',
				...(item.phu_trach ?? []),
				...(item.phu_trach_doc_duoc ?? []),
				...(item.chi_tiet ?? []),
				item.vuong_mac ?? ''
			].join(' ')
		);
	const found = (item: Parameters<typeof searchable>[0], words: string[]) =>
		!words.length || words.every((word) => searchable(item).includes(word));
	// Items without the value sorted on (no deadline, never updated...) come last; ties keep the tracker's order.
	const sortValue = (item: TrackerWorkItem, by: SortBy): string | number | null => {
		if (by === 'due') return item.han ? `${item.han} ${item.han_gio ?? '99:99'}` : null;
		if (by === 'updated') return item.cap_nhat_luc ?? item.tao_luc ?? null;
		if (by === 'created') return item.tao_luc ?? null;
		if (by === 'name') return item.ten ?? null;
		if (by === 'progress') return item.tien_do ?? (isDone(item) ? 100 : null);
		return null;
	};
	const sortItems = (list: TrackerWorkItem[], by: SortBy) => {
		if (by === 'default') return list;
		const newestFirst = by === 'updated' || by === 'created';
		return list
			.map((item, index) => ({ item, index, value: sortValue(item, by) }))
			.sort((a, b) => {
				if (a.value === null || b.value === null)
					return a.value === b.value ? a.index - b.index : a.value === null ? 1 : -1;
				const order =
					typeof a.value === 'number' && typeof b.value === 'number'
						? a.value - b.value
						: String(a.value).localeCompare(String(b.value), 'vi');
				return (newestFirst ? -order : order) || a.index - b.index;
			})
			.map(({ item }) => item);
	};
	$: visibleItems = sortItems(
		all.filter((item) => matches(item, filter, hideCompleted) && found(item, queryWords)),
		sortBy
	);
	$: canManage = tracker?.can_manage ?? false;
	// Changes by hand follow the channel's edit level: a manager may be held back ('admin' level); at the
	// 'thanh_vien' level a member reports on the work given to them; at 'moi_nguoi' every member may do what a
	// manager may.
	$: canEdit = tracker?.can_edit ?? canManage;
	$: manageEdits = (canManage || tracker?.edit_level === 'moi_nguoi') && canEdit;
	$: memberReports = !canManage && canEdit && tracker?.edit_level === 'thanh_vien';
	const canEditItem = (item: TrackerWorkItem) => manageEdits || (memberReports && isMine(item));
	$: archive = tracker?.archive ?? [];
	$: waiting = manageEdits ? (tracker?.state?.cho_xac_nhan ?? []) : [];
	$: if (filter === 'waiting' && !waiting.length) filter = 'all';
	// Waiting entries grouped by why they wait (a file's planned steps, a source deleted...), largest group first.
	$: waitingGroups = [
		...waiting
			.filter((entry) => found(entry, queryWords))
			.reduce((groups, entry) => {
				const reason = entry.ly_do || $i18n.t('Source unclear, not assigned');
				return groups.set(reason, [...(groups.get(reason) ?? []), entry]);
			}, new Map<string, TrackerPendingItem[]>())
			.entries()
	]
		.map(([reason, entries]) => ({ reason, entries }))
		.sort((a, b) => b.entries.length - a.entries.length);
	const resolveMany = (entries: TrackerPendingItem[], confirm: boolean) =>
		act(
			() =>
				resolvePendingTrackerItems(
					localStorage.token,
					channel.id,
					entries.map((e) => e.id as string),
					confirm
				),
			confirm
				? $i18n.t('{{count}} work items added to the progress', { count: entries.length })
				: $i18n.t('{{count}} waiting items deleted', { count: entries.length })
		);

	// An item with several owners appears under each of them; items without an owner come last.
	const groupByPerson = (list: TrackerWorkItem[], unassigned: string) => {
		const groups = new Map<string, TrackerWorkItem[]>();
		for (const item of list) {
			for (const owner of item.phu_trach?.length ? item.phu_trach : [unassigned]) {
				groups.set(owner, [...(groups.get(owner) ?? []), item]);
			}
		}
		return [...groups.entries()]
			.map(([name, items]) => ({ name, items, overdue: items.filter(isOverdue).length }))
			.sort((a, b) =>
				a.name === unassigned
					? 1
					: b.name === unassigned
						? -1
						: b.overdue - a.overdue || a.name.localeCompare(b.name, 'vi')
			);
	};
	$: people = groupBy === 'person' ? groupByPerson(visibleItems, $i18n.t('Unassigned')) : [];

	const setFilter = (value: Filter) =>
		(filter = filter === value && value !== 'all' ? 'all' : value);

	const showItem = async (item: TrackerWorkItem) => {
		filter = 'all';
		query = '';
		hideCompleted = false;
		groupBy = 'task';
		await tick();
		document
			.getElementById(`progress-item-${item.id}`)
			?.scrollIntoView({ behavior: 'smooth', block: 'center' });
	};

	const act = async (action: () => Promise<unknown>, success: string) => {
		busy = true;
		menuFor = null;
		try {
			await action();
			toast.success(success);
			await load();
		} catch (error: any) {
			toast.error(`${error?.detail ?? error}`);
		} finally {
			busy = false;
		}
	};
	const closeItem = (item: TrackerWorkItem) =>
		act(
			() => archiveTrackerItems(localStorage.token, channel.id, [item.id], 'dong'),
			$i18n.t('Work item closed')
		);
	const cancelItem = (item: TrackerWorkItem) =>
		act(
			() => archiveTrackerItems(localStorage.token, channel.id, [item.id], 'huy'),
			$i18n.t('Work item cancelled')
		);
	// Not real work (the AI read it wrong): out of the progress and reports, and never read again as work.
	const deleteItem = (item: TrackerWorkItem) =>
		act(
			() => archiveTrackerItems(localStorage.token, channel.id, [item.id], 'xoa'),
			$i18n.t('Work item deleted')
		);
	const closeDone = () =>
		act(
			() => closeDoneTrackerItems(localStorage.token, channel.id),
			$i18n.t('Completed items closed')
		);
	const reopen = (itemId: string) =>
		act(
			() => reopenTrackerItem(localStorage.token, channel.id, itemId),
			$i18n.t('Work item reopened')
		);
	const confirmPending = (itemId: string) =>
		act(
			() => confirmPendingTrackerItem(localStorage.token, channel.id, itemId),
			$i18n.t('Work item added to the progress; assign who does it')
		);
	// A message asked to cancel it: cancelled as by hand (archived, listed as cancelled, can be reopened).
	const cancelPending = (itemId: string) =>
		act(
			() => cancelPendingTrackerItem(localStorage.token, channel.id, itemId),
			$i18n.t('Work item cancelled')
		);
	// Hours read from a file: recorded in the timesheet, also for people outside the channel; never a work item.
	const approveHours = (itemId: string) =>
		act(
			() => confirmPendingTrackerItem(localStorage.token, channel.id, itemId),
			$i18n.t('Hours recorded in the timesheet')
		);
	const dismissHours = (itemId: string) =>
		act(
			() => deletePendingTrackerItem(localStorage.token, channel.id, itemId),
			$i18n.t('Hours left out')
		);
	const deletePending = (itemId: string) =>
		act(
			() => deletePendingTrackerItem(localStorage.token, channel.id, itemId),
			$i18n.t('Suggested work item deleted')
		);

	const fromNs = (ns: number | null) =>
		ns ? dayjs(Math.floor(ns / 1e6)).format('DD/MM HH:mm') : '';
	const sourceIds = (sources: string[] = []) =>
		sources.filter((s) => s.startsWith('msg:')).map((s) => s.slice(4));

	// Rows of an imported task table ("table:<sheet>:<code>#<part>"), shown by their code so an item can be
	// traced back to the row (feedback, ticket...) it came from.
	const tableRefs = (sources: string[] = []) => [
		...new Map(
			sources
				.filter((s) => s.startsWith('table:'))
				.map((s) => {
					const [, sheet, ...rest] = s.split(':');
					const code = rest.join(':').replace(/#\d+$/, '');
					return [code, { code, sheet }] as [string, { code: string; sheet: string }];
				})
		).values()
	];

	const load = async () => {
		if (!channel?.id) return;
		try {
			tracker = await getTrackerState(localStorage.token, channel.id);
			if (tracker) team = await getChannelTeam(localStorage.token, channel.id).catch(() => team);
			if (expanded.history) {
				items = (await getTrackerItems(localStorage.token, channel.id)).reverse();
			}
		} catch (error: any) {
			console.error(error);
		} finally {
			loading = false;
			if (!barsReady && tracker?.state) {
				await tick();
				requestAnimationFrame(() => (barsReady = true));
			}
		}
	};

	const refresh = async () => {
		refreshing = true;
		try {
			await refreshTrackerState(localStorage.token, channel.id);
			toast.success($i18n.t('Progress update requested'));
		} catch (error: any) {
			toast.error(`${error?.detail ?? error}`);
		} finally {
			refreshing = false;
		}
	};

	$: (channel?.id, (loading = true), (barsReady = false), (filter = 'all'), (query = ''), load());

	const RING = 2 * Math.PI * 34;

	const onVisible = () => document.visibilityState === 'visible' && load();

	onMount(() => {
		timer = setInterval(load, POLL_MS);
		document.addEventListener('visibilitychange', onVisible);
		window.addEventListener('focus', onVisible);
	});
	onDestroy(() => {
		if (timer) clearInterval(timer);
		document.removeEventListener('visibilitychange', onVisible);
		window.removeEventListener('focus', onVisible);
	});
</script>

<svelte:window
	on:click={() => (menuFor = null)}
	on:keydown={(e) => e.key === 'Escape' && (menuFor = null)}
/>

<div class="flex flex-col h-full w-full bg-white dark:bg-gray-900">
	<div class="flex items-start justify-between px-4 pt-3 pb-2 shrink-0">
		<div class="min-w-0">
			<div class="text-sm font-semibold text-gray-900 dark:text-gray-100">
				{$i18n.t('Work progress')}
			</div>
			<div
				class="mt-0.5 flex flex-wrap items-center gap-x-1.5 gap-y-0.5 text-xs text-gray-500 dark:text-gray-400"
			>
				<span
					class="rounded-full bg-blue-50 px-1.5 py-px text-[0.625rem] font-semibold uppercase tracking-wide text-blue-700 dark:bg-blue-950 dark:text-blue-300"
					>{$i18n.t('AI summary')}</span
				>
				{#if tracker?.processed_at}
					{$i18n.t('Updated {{time}}', { time: fromNs(tracker.processed_at) })}
				{:else}
					{$i18n.t('Not summarized yet')}
				{/if}
				{#if tracker?.processing}
					· {$i18n.t('Summarizing...')}
				{:else if tracker?.pending_count}
					· {$i18n.t('{{count}} new messages pending', { count: tracker.pending_count })}
				{/if}
			</div>
			{#if !tracker?.processing && tracker?.next_attempt_at}
				<div class="mt-0.5 text-xs text-red-600 dark:text-red-400 break-words">
					{$i18n.t('Last summary failed, retrying at {{time}}', {
						time: fromNs(tracker.next_attempt_at)
					})}
					{#if tracker.last_error}
						<Tooltip content={tracker.last_error}>
							<span class="underline decoration-dotted cursor-help">{$i18n.t('Details')}</span>
						</Tooltip>
					{/if}
				</div>
			{/if}
		</div>
		<div class="flex items-center gap-0.5 text-gray-500 dark:text-gray-400">
			{#if canEdit && tracker?.state}
				<Tooltip content={$i18n.t('Add work item')}>
					<button
						class="flex size-7 items-center justify-center rounded-lg text-base leading-none hover:bg-gray-50 dark:hover:bg-gray-800 transition-colors"
						aria-label={$i18n.t('Add work item')}
						type="button"
						on:click={() => (editFor = 'new')}>+</button
					>
				</Tooltip>
			{/if}
			<Tooltip content={$i18n.t('Changes by hand')}>
				<button
					class="flex size-7 items-center justify-center rounded-lg text-xs hover:bg-gray-50 dark:hover:bg-gray-800 transition-colors"
					aria-label={$i18n.t('Changes by hand')}
					type="button"
					on:click={() => (showEditLog = true)}
					><svg
							class="size-4"
							viewBox="0 0 24 24"
							fill="none"
							stroke="currentColor"
							stroke-width="1.5"
							stroke-linecap="round"
							stroke-linejoin="round"
							aria-hidden="true"><path d="M3 12a9 9 0 1 0 3-6.7L3 8" /><path d="M3 3v5h5M12 7v5l3 2" /></svg
						></button
				>
			</Tooltip>
			<Tooltip content={$i18n.t('Update now')}>
				<button
					class="flex size-7 items-center justify-center rounded-lg hover:bg-gray-50 dark:hover:bg-gray-800 transition-colors"
					aria-label={$i18n.t('Update now')}
					type="button"
					disabled={refreshing}
					on:click={refresh}
				>
					<ArrowPath className="size-3.5 {refreshing ? 'animate-spin' : ''}" strokeWidth="1.5" />
				</button>
			</Tooltip>
			<button
				class="flex size-7 items-center justify-center rounded-lg hover:bg-gray-50 dark:hover:bg-gray-800 transition-colors"
				aria-label={$i18n.t('Close')}
				type="button"
				on:click={onClose}
			>
				<XMark className="size-4" />
			</button>
		</div>
	</div>

	<div class="flex shrink-0 gap-4 px-4 pb-2 text-xs" role="tablist">
		{#each [['progress', $i18n.t('Progress')], ['timesheet', $i18n.t('Timesheet')]] as [value, label]}
			<button
				type="button"
				role="tab"
				aria-selected={tab === value}
				class="border-b-2 pb-1 transition {tab === value
					? 'border-gray-900 font-medium text-gray-900 dark:border-white dark:text-white'
					: 'border-transparent text-gray-500 hover:text-gray-900 dark:hover:text-white'}"
				on:click={() => (tab = value as typeof tab)}>{label}</button
			>
		{/each}
	</div>

	<div class="flex-1 overflow-y-auto px-3 pb-4 text-sm flex flex-col gap-3 [&>*]:shrink-0">
		{#if tab === 'timesheet'}
			<TimesheetPanel
				channelId={channel.id}
				onChanged={load}
				onOpenWork={(id) => (detailFor = id)}
				version={detailVersion}
			/>
		{:else if loading && !tracker}
			<!-- Skeleton while the first state loads -->
			<div class="flex flex-col gap-3 animate-pulse" aria-busy="true">
				<div class="h-24 rounded-2xl bg-gray-100 dark:bg-gray-850"></div>
				<div class="h-16 rounded-xl bg-gray-100 dark:bg-gray-850"></div>
				<div class="h-20 rounded-xl bg-gray-100 dark:bg-gray-850"></div>
				<div class="h-20 rounded-xl bg-gray-100 dark:bg-gray-850"></div>
			</div>
		{:else if !tracker?.state}
			<div class="text-gray-500 dark:text-gray-400 py-6 text-center text-xs">
				{$i18n.t(
					'No summary yet. Progress is summarized automatically a short while after new messages are posted.'
				)}
			</div>
		{:else}
			{@const state = tracker.state}

			<!-- Summary: average progress of open items and counts that filter the list -->
			<div
				class="grid grid-cols-[4.5rem_1fr] items-center gap-3.5 rounded-2xl bg-gray-50 dark:bg-gray-850 p-3"
			>
				<div class="relative size-[4.5rem]" aria-label={$i18n.t('average')}>
					<svg viewBox="0 0 80 80" class="size-full -rotate-90">
						<circle
							cx="40"
							cy="40"
							r="34"
							fill="none"
							stroke-width="7"
							class="stroke-gray-200 dark:stroke-gray-700"
						/>
						<circle
							cx="40"
							cy="40"
							r="34"
							fill="none"
							stroke-width="7"
							stroke-linecap="round"
							class="stroke-blue-500 transition-[stroke-dashoffset] duration-1000 ease-out"
							stroke-dasharray={RING}
							stroke-dashoffset={RING * (1 - (barsReady ? average : 0) / 100)}
						/>
					</svg>
					<div class="absolute inset-0 grid place-items-center text-center leading-none">
						<div>
							<div class="text-lg font-semibold tabular-nums text-gray-900 dark:text-gray-100">
								{average}%
							</div>
							<div class="mt-0.5 text-[0.5rem] text-gray-500">{$i18n.t('average')}</div>
						</div>
					</div>
				</div>
				<div class="min-w-0">
					<div class="mb-1 text-xs text-gray-500 dark:text-gray-400">
						{$i18n.t('{{count}} open work items', { count: open.length })}
					</div>
					<div class="grid grid-cols-2 gap-x-1 gap-y-0.5">
						{#each stats as stat (stat.key)}
							<button
								type="button"
								class="-ml-1.5 flex min-w-0 items-center gap-1.5 rounded-md px-1.5 py-0.5 text-left text-xs transition {filter ===
								stat.key
									? 'bg-white text-gray-900 shadow-sm dark:bg-gray-800 dark:text-white'
									: 'text-gray-500 hover:bg-white hover:text-gray-900 dark:text-gray-400 dark:hover:bg-gray-800 dark:hover:text-white'}"
								aria-pressed={filter === stat.key}
								on:click={() => setFilter(stat.key)}
							>
								<span class="size-2 shrink-0 rounded-full {stat.dot}"></span>
								<span class="font-semibold tabular-nums text-gray-900 dark:text-gray-100"
									>{stat.count}</span
								>
								<span class="truncate">{$i18n.t(stat.label)}</span>
							</button>
						{/each}
					</div>
				</div>
			</div>

			<!-- Needs attention: overdue, due today or tomorrow, blocked -->
			{#if attention.length}
				<div class="overflow-hidden rounded-xl border border-red-100 dark:border-red-900/40">
					<div
						class="flex items-center gap-1.5 bg-red-50 px-3 py-1.5 text-[0.6875rem] font-semibold uppercase tracking-wide text-red-700 dark:bg-red-950/50 dark:text-red-300"
					>
						<svg
							class="size-3.5"
							viewBox="0 0 24 24"
							fill="none"
							stroke="currentColor"
							stroke-width="2"
							stroke-linecap="round"
							stroke-linejoin="round"
							aria-hidden="true"
							><path d="M12 9v4M12 17h.01" /><path
								d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"
							/></svg
						>
						{$i18n.t('Needs attention')} ({attention.length})
					</div>
					<ul class="flex flex-col p-1">
						{#each attention as item (item.id ?? item.ten)}
							{@const tag = dueTag(item)}
							<li>
								<button
									type="button"
									class="grid w-full grid-cols-[3px_1fr_auto_auto] items-center gap-2.5 rounded-lg px-2 py-1.5 text-left hover:bg-gray-50 dark:hover:bg-gray-850"
									on:click={() => showItem(item)}
								>
									<span
										class="h-6 w-[3px] rounded-full {isOverdue(item) ||
										item.trang_thai === 'bi_chan'
											? 'bg-red-500'
											: 'bg-amber-500'}"
									></span>
									<span class="truncate text-xs text-gray-800 dark:text-gray-200" title={item.ten}
										>{item.ten}</span
									>
									{#if item.trang_thai === 'bi_chan' && !isOverdue(item)}
										<span
											class="whitespace-nowrap rounded-full px-1.5 py-0.5 text-[0.625rem] font-medium {STATUS
												.bi_chan.pill}">{$i18n.t('Blocked')}</span
										>
									{:else if tag}
										<span
											class="whitespace-nowrap rounded-full px-1.5 py-0.5 text-[0.625rem] font-medium {tag.className}"
											>{tag.text}</span
										>
									{/if}
									<span class="flex">
										{#each item.phu_trach.slice(0, 3) as name, i}
											<span
												class="grid size-5 place-items-center rounded-full border-2 border-white text-[0.5625rem] font-semibold text-white dark:border-gray-900 {avatarColor(
													name
												)} {i ? '-ml-1.5' : ''}"
												title={name}>{initial(name)}</span
											>
										{/each}
									</span>
								</button>
							</li>
						{/each}
					</ul>
				</div>
			{/if}

			{#if all.length || waiting.length}
				<!-- Search over the list (and the waiting entries), and how the list is shown -->
				<div class="flex items-center gap-1.5">
					<div class="relative min-w-0 flex-1">
						<input
							type="search"
							bind:value={query}
							placeholder={$i18n.t('Search work items')}
							aria-label={$i18n.t('Search work items')}
							class="w-full rounded-lg border border-gray-200 bg-transparent py-1.5 pl-8 pr-7 text-xs outline-none placeholder:text-gray-400 focus:border-gray-400 dark:border-gray-800 dark:focus:border-gray-600"
						/>
						<svg
							class="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-gray-400"
							xmlns="http://www.w3.org/2000/svg"
							fill="none"
							viewBox="0 0 24 24"
							stroke-width="2"
							stroke="currentColor"
							aria-hidden="true"
							><path
								stroke-linecap="round"
								stroke-linejoin="round"
								d="m21 21-4.35-4.35M10.5 18a7.5 7.5 0 1 1 0-15 7.5 7.5 0 0 1 0 15Z"
							/></svg
						>
						{#if query}
							<button
								type="button"
								class="absolute right-2 top-1/2 -translate-y-1/2 text-gray-400 hover:text-gray-700 dark:hover:text-gray-200"
								aria-label={$i18n.t('Clear search')}
								on:click={() => (query = '')}>✕</button
							>
						{/if}
					</div>
					{#if filter !== 'waiting'}
						<div class="relative shrink-0">
							<button
								type="button"
								class="flex h-[1.875rem] items-center gap-1 rounded-lg border px-2 text-xs transition {menuFor ===
									LIST_MENU ||
								sortBy !== 'default' ||
								groupBy === 'person' ||
								hideCompleted
									? 'border-gray-400 text-gray-900 dark:border-gray-600 dark:text-white'
									: 'border-gray-200 text-gray-600 hover:text-gray-900 dark:border-gray-800 dark:text-gray-400 dark:hover:text-white'}"
								aria-haspopup="menu"
								aria-expanded={menuFor === LIST_MENU}
								on:click|stopPropagation={() => (menuFor = menuFor === LIST_MENU ? null : LIST_MENU)}
							>
								<svg
									class="size-3.5"
									viewBox="0 0 24 24"
									fill="none"
									stroke="currentColor"
									stroke-width="2"
									stroke-linecap="round"
									aria-hidden="true"><path d="M4 7h16M7 12h10M10 17h4" /></svg
								>
								{$i18n.t('View')}
							</button>
							{#if menuFor === LIST_MENU}
								<div
									class="absolute right-0 top-9 z-30 flex w-60 flex-col rounded-xl border border-gray-100 bg-white p-1 text-xs shadow-lg dark:border-gray-800 dark:bg-gray-900"
									role="menu"
									transition:slide={{ duration: 120 }}
								>
									<div class={menuTitle}>{$i18n.t('Group work items')}</div>
									{#each GROUPS as [value, label] (value)}
										<button
											type="button"
											role="menuitemradio"
											aria-checked={groupBy === value}
											class={menuRow}
											on:click={() => (groupBy = value)}
											><span>{$i18n.t(label)}</span>{#if groupBy === value}<span aria-hidden="true"
													>✓</span
												>{/if}</button
										>
									{/each}
									<div class="{menuTitle} mt-1 border-t border-gray-100 dark:border-gray-800">
										{$i18n.t('Sort work items')}
									</div>
									{#each SORTS as [value, label] (value)}
										<button
											type="button"
											role="menuitemradio"
											aria-checked={sortBy === value}
											class={menuRow}
											on:click={() => (sortBy = value)}
											><span>{$i18n.t(label)}</span>{#if sortBy === value}<span aria-hidden="true"
													>✓</span
												>{/if}</button
										>
									{/each}
									{#if completedCount}
										<div class="my-1 border-t border-gray-100 dark:border-gray-800"></div>
										<button
											type="button"
											role="menuitem"
											class={menuRow}
											on:click={() => (hideCompleted = !hideCompleted)}
											>{hideCompleted
												? $i18n.t('Show completed ({{count}})', { count: completedCount })
												: $i18n.t('Hide completed ({{count}})', { count: completedCount })}</button
										>
										{#if manageEdits}
											<button
												type="button"
												role="menuitem"
												class={menuRow}
												disabled={busy}
												on:click={() => {
													confirm = { kind: 'close-done' };
													showConfirm = true;
												}}>{$i18n.t('Close completed ({{count}})', { count: completedCount })}</button
											>
										{/if}
									{/if}
								</div>
							{/if}
						</div>
					{/if}
				</div>

				<!-- Lists. Overdue, blocked, in progress and done are the counters above. -->
				<div
					class="-mt-1 flex flex-wrap items-center gap-1"
					role="group"
					aria-label={$i18n.t('Filter')}
				>
					{#each lists as entry (entry.key)}
						<button
							type="button"
							class="shrink-0 whitespace-nowrap rounded-full px-2.5 py-1 text-xs transition {filter ===
							entry.key
								? 'bg-gray-900 font-medium text-white dark:bg-gray-100 dark:text-gray-900'
								: 'text-gray-600 hover:bg-gray-100 hover:text-gray-900 dark:text-gray-400 dark:hover:bg-gray-800 dark:hover:text-white'}"
							aria-pressed={filter === entry.key}
							on:click={() => (filter = entry.key)}
							>{$i18n.t(entry.label)}
							<span
								class="ml-0.5 tabular-nums {filter === entry.key
									? 'opacity-70'
									: (entry.tone ?? 'text-gray-400 dark:text-gray-500')}">{entry.count}</span
							></button
						>
					{/each}
				</div>

				{#if filter === 'waiting'}
					<!-- Not in the progress nor its totals until a manager adds them (or a message assigns them). -->
					<p class="px-0.5 text-xs leading-snug text-gray-500 dark:text-gray-400">
						{$i18n.t(
							'These work items are not counted in the progress yet. Add the ones to follow (then assign who and when), or delete them. A message that assigns one also adds it.'
						)}
						{#if waiting.some((entry) => entry.gio_cho?.dong?.length)}
							{$i18n.t('Approving hours records them in the timesheet; it adds no work item.')}
						{/if}
					</p>
					{#each waitingGroups as group (group.reason)}
						<section
							class="flex flex-col gap-2 rounded-xl border border-violet-100 px-3 py-2.5 dark:border-violet-900/50"
						>
							<div class="flex flex-wrap items-center justify-between gap-2">
								<span class="min-w-0 text-xs font-medium text-violet-800 dark:text-violet-200"
									>{group.reason} ({group.entries.length})</span
								>
								{#if group.entries.length > 1 && !group.entries.some((e) => e.de_nghi_huy || e.gio_cho?.msg)}
									<span class="flex shrink-0 gap-1 text-xs">
										<button
											type="button"
											class="rounded-md bg-gray-900 px-2 py-0.5 text-white hover:bg-gray-700 disabled:opacity-50 dark:bg-white dark:text-gray-900 dark:hover:bg-gray-200"
											disabled={busy}
											on:click={() => resolveMany(group.entries, true)}>{$i18n.t('Add all')}</button
										>
										<button
											type="button"
											class="rounded-md px-1.5 py-0.5 text-gray-600 hover:bg-gray-100 hover:text-gray-900 disabled:opacity-50 dark:text-gray-300 dark:hover:bg-gray-800 dark:hover:text-white"
											disabled={busy}
											on:click={() => resolveMany(group.entries, false)}
											>{$i18n.t('Delete all')}</button
										>
									</span>
								{/if}
							</div>
							<ul class="flex flex-col divide-y divide-gray-100 dark:divide-gray-800">
								{#each group.entries as entry (entry.id)}
									<li class="flex items-start justify-between gap-2 py-1.5 text-xs">
										<div class="min-w-0">
											<div class="break-words font-medium text-gray-800 dark:text-gray-200">
												{entry.ten}
											</div>
											{#if entry.chi_tiet?.length}
												<ul class="ml-4 list-disc text-gray-500 dark:text-gray-400">
													{#each entry.chi_tiet.slice(0, 3) as point}<li>{point}</li>{/each}
												</ul>
											{/if}
											<div
												class="mt-0.5 flex flex-wrap items-center gap-1.5 text-gray-500 dark:text-gray-400"
											>
												{#if entry.gio_cho?.msg}
													<!-- Hours, not work: no owner nor due date -->
												{:else if (entry.phu_trach?.length ? entry.phu_trach : entry.phu_trach_doc_duoc)?.length}
													<span
														>{$i18n.t('Assigned to')}: {(entry.phu_trach?.length
															? entry.phu_trach
															: entry.phu_trach_doc_duoc
														).join(', ')}</span
													>
												{:else}
													<span class="text-amber-700 dark:text-amber-300"
														>{$i18n.t('Unassigned')}</span
													>
												{/if}
												{#if !entry.gio_cho?.msg}
													<button
														type="button"
														class="underline decoration-dotted hover:text-gray-800 dark:hover:text-gray-200"
														on:click={() => openDue(entry)}
														>{entry.han
															? `${$i18n.t('Due')} ${dayjs(entry.han).format('DD/MM/YYYY')}`
															: $i18n.t('Set due date')}</button
													>
												{/if}
												{#each sourceIds(entry.tin_lien_quan).slice(-3) as messageId, index}
													<button
														type="button"
														class="underline decoration-dotted hover:text-gray-800 dark:hover:text-gray-200"
														on:click={() => onSource(messageId)}
													>
														{$i18n.t('Message')}
														{index + 1}
													</button>
												{/each}
												{#each tableRefs(entry.tin_lien_quan).slice(0, 2) as ref}
													<span class="text-gray-400" title={ref.sheet}>{ref.code}</span>
												{/each}
											</div>
										</div>
										<div class="flex shrink-0 gap-1">
											{#if entry.gio_cho?.msg}
												{#if entry.gio_cho.dong?.length && canManage}
													<button
														type="button"
														class="rounded-md bg-gray-900 px-2 py-0.5 text-white hover:bg-gray-700 disabled:opacity-50 dark:bg-white dark:text-gray-900 dark:hover:bg-gray-200"
														disabled={busy}
														on:click={() => approveHours(entry.id ?? '')}
													>
														{$i18n.t('Approve, record hours')}
													</button>
												{/if}
												<button
													type="button"
													class="rounded-md px-1.5 py-0.5 text-gray-600 hover:bg-gray-100 hover:text-gray-900 disabled:opacity-50 dark:text-gray-300 dark:hover:bg-gray-800 dark:hover:text-white"
													disabled={busy}
													on:click={() => dismissHours(entry.id ?? '')}
												>
													{$i18n.t('Leave out')}
												</button>
											{:else if entry.de_nghi_huy}
												<button
													type="button"
													class="rounded-md bg-gray-900 px-2 py-0.5 text-white hover:bg-gray-700 disabled:opacity-50 dark:bg-white dark:text-gray-900 dark:hover:bg-gray-200"
													disabled={busy}
													on:click={() => cancelPending(entry.id ?? '')}
												>
													{$i18n.t('Confirm cancel')}
												</button>
												<button
													type="button"
													class="rounded-md px-1.5 py-0.5 text-gray-600 hover:bg-gray-100 hover:text-gray-900 disabled:opacity-50 dark:text-gray-300 dark:hover:bg-gray-800 dark:hover:text-white"
													disabled={busy}
													on:click={() => confirmPending(entry.id ?? '')}
												>
													{$i18n.t('Do not cancel')}
												</button>
											{:else}
												<button
													type="button"
													class="rounded-md bg-gray-900 px-2 py-0.5 text-white hover:bg-gray-700 disabled:opacity-50 dark:bg-white dark:text-gray-900 dark:hover:bg-gray-200"
													disabled={busy}
													on:click={() => confirmPending(entry.id ?? '')}
												>
													{$i18n.t('Add to progress')}
												</button>
												<button
													type="button"
													class="rounded-md px-1.5 py-0.5 text-gray-600 hover:bg-gray-100 hover:text-gray-900 disabled:opacity-50 dark:text-gray-300 dark:hover:bg-gray-800 dark:hover:text-white"
													disabled={busy}
													on:click={() => deletePending(entry.id ?? '')}
												>
													{$i18n.t('Delete')}
												</button>
											{/if}
										</div>
									</li>
								{/each}
							</ul>
						</section>
					{/each}
				{:else if visibleItems.length === 0}
					<div class="py-4 text-center text-xs text-gray-500">
						{$i18n.t('No work items match the filter.')}
					</div>
				{:else if groupBy === 'task'}
					<ul class="flex flex-col gap-2">
						{#each visibleItems as item (item.id ?? item.ten)}
							{@const tag = dueTag(item)}
							{@const status = STATUS[item.trang_thai] ?? STATUS.dang_lam}
							<li
								id="progress-item-{item.id}"
								class="group/item relative rounded-xl border border-gray-100 py-2.5 pl-4 pr-2.5 transition-colors hover:border-gray-200 dark:border-gray-800 dark:hover:border-gray-700"
								animate:flip={{ duration: 250 }}
								out:fly={{ x: 16, duration: 220 }}
							>
								<span
									class="absolute left-0 top-2.5 bottom-2.5 w-[3px] rounded-r-full {status.color}"
									aria-hidden="true"
								></span>
								<div class="flex items-start justify-between gap-2">
									<div
										class="min-w-0 break-words text-[0.8125rem] font-medium leading-snug text-gray-900 dark:text-gray-100"
									>
										{#if item.ma_viec}
											{@const group = tracker?.codes?.[item.id]?.ma_nhom}
											<div
												class="font-mono text-[0.6875rem] font-normal text-gray-500 dark:text-gray-400"
												title={item.ma_cu?.length
													? $i18n.t('Before: {{codes}}', { codes: item.ma_cu.join(', ') })
													: undefined}
											>
												{item.ma_viec}{group ? ` · ${group}` : ''}
											</div>
										{/if}
										<button
											type="button"
											class="text-left hover:underline"
											title={$i18n.t('Progress and time of this work')}
											on:click={() => (detailFor = item.id)}>{item.ten}</button
										>
									</div>
									<div class="flex shrink-0 items-center gap-0.5">
										<span class="rounded-full px-2 py-0.5 text-[0.6875rem] {status.pill}">
											{$i18n.t(status.label)}
										</span>
										{#if canEditItem(item) && item.id}
											<div class="relative">
												<button
													type="button"
													class="flex size-6 items-center justify-center rounded-md text-gray-500 transition hover:bg-gray-100 hover:text-gray-900 dark:hover:bg-gray-800 dark:hover:text-white {menuFor ===
													item.id
														? 'opacity-100'
														: 'opacity-100 md:opacity-0 md:group-hover/item:opacity-100 md:group-focus-within/item:opacity-100'}"
													aria-label={$i18n.t('Options')}
													aria-haspopup="menu"
													aria-expanded={menuFor === item.id}
													disabled={busy}
													on:click|stopPropagation={(e) => {
														menuUp =
															e.currentTarget.getBoundingClientRect().bottom >
															window.innerHeight - 120;
														menuFor = menuFor === item.id ? null : item.id;
													}}
												>
													<EllipsisHorizontal className="size-4" />
												</button>
												{#if menuFor === item.id}
													<div
														class="absolute right-0 {menuUp
															? 'bottom-7'
															: 'top-7'} z-30 flex min-w-36 flex-col rounded-xl border border-gray-100 bg-white p-1 shadow-lg dark:border-gray-800 dark:bg-gray-900"
														role="menu"
														transition:slide={{ duration: 120 }}
													>
														<button
															type="button"
															role="menuitem"
															class="flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-left text-xs text-gray-700 hover:bg-gray-50 dark:text-gray-200 dark:hover:bg-gray-800"
															on:click|stopPropagation={() => {
																menuFor = null;
																editFor = item;
															}}
															><span aria-hidden="true">✏️</span>{$i18n.t('Edit work item')}</button
														>
														{#if manageEdits}
														<button
															type="button"
															role="menuitem"
															class="flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-left text-xs text-gray-700 hover:bg-gray-50 dark:text-gray-200 dark:hover:bg-gray-800"
															on:click|stopPropagation={() => openAssign(item)}
															><span aria-hidden="true">👤</span>{$i18n.t('Assign owner')}</button
														>
														<button
															type="button"
															role="menuitem"
															class="flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-left text-xs text-gray-700 hover:bg-gray-50 dark:text-gray-200 dark:hover:bg-gray-800"
															on:click|stopPropagation={() => openDue(item)}
															><span aria-hidden="true">📅</span>{$i18n.t('Set due date')}</button
														>
														<button
															type="button"
															role="menuitem"
															class="flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-left text-xs text-green-700 hover:bg-green-50 dark:text-green-400 dark:hover:bg-green-950/40"
															on:click|stopPropagation={() => closeItem(item)}
															><span aria-hidden="true">✓</span>{$i18n.t(
																'Complete & close'
															)}</button
														>
														<button
															type="button"
															role="menuitem"
															class="rounded-lg px-2.5 py-1.5 text-left text-xs text-red-600 hover:bg-red-50 dark:text-red-400 dark:hover:bg-red-950/40"
															on:click|stopPropagation={() => {
																menuFor = null;
																confirm = { kind: 'cancel', item };
																showConfirm = true;
															}}
															><span aria-hidden="true" class="mr-1.5">✕</span>{$i18n.t(
																'Cancel item'
															)}</button
														>
														<button
															type="button"
															role="menuitem"
															class="rounded-lg px-2.5 py-1.5 text-left text-xs text-gray-500 hover:bg-gray-50 dark:text-gray-400 dark:hover:bg-gray-800"
															on:click|stopPropagation={() => {
																menuFor = null;
																confirm = { kind: 'delete', item };
																showConfirm = true;
															}}
															><span aria-hidden="true" class="mr-1.5">🗑</span>{$i18n.t(
																'Delete (not real work)'
															)}</button
														>
														{/if}
													</div>
												{/if}
											</div>
										{/if}
									</div>
								</div>
								{#if item.tien_do !== null && item.tien_do !== undefined}
									<div class="mt-2 flex items-center gap-2">
										<div
											class="h-1.5 flex-1 overflow-hidden rounded-full bg-gray-100 dark:bg-gray-800"
										>
											<div
												class="h-full rounded-full transition-[width] duration-1000 ease-out {barColor(
													item
												)}"
												style="width: {barsReady ? item.tien_do : 0}%"
											></div>
										</div>
										<span class="w-9 text-right text-xs tabular-nums text-gray-500"
											>{item.tien_do}%</span
										>
									</div>
								{/if}
								<div
									class="mt-2 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-gray-500 dark:text-gray-400"
								>
									{#if !item.phu_trach?.length && item.chua_giao}
										<span
											class="whitespace-nowrap rounded-full bg-amber-50 px-1.5 py-0.5 text-[0.6875rem] text-amber-700 dark:bg-amber-950/50 dark:text-amber-300"
											>{$i18n.t('Unassigned')}</span
										>
									{/if}
									{#if item.phu_trach?.length}
										<span class="flex min-w-0 items-center gap-1.5">
											<span class="flex shrink-0">
												{#each item.phu_trach.slice(0, 3) as name, i}
													<span
														class="grid size-5 place-items-center rounded-full border-2 border-white text-[0.5625rem] font-semibold text-white dark:border-gray-900 {avatarColor(
															name
														)} {i ? '-ml-1.5' : ''}"
														title={name}>{initial(name)}</span
													>
												{/each}
											</span>
											<span class="truncate">{item.phu_trach.join(', ')}</span>
										</span>
									{/if}
									<!-- The dates are in the details; here only that it is late or due now. -->
									{#if tag && (daysLeft(item) ?? 2) <= 1}
										<span
											class="whitespace-nowrap rounded-full px-1.5 py-0.5 text-[0.6875rem] {tag.className}"
											>{tag.text}</span
										>
									{/if}
									{#if item.id}
										<button
											type="button"
											class="ml-auto whitespace-nowrap rounded-md px-1.5 py-0.5 text-[0.6875rem] text-blue-600 hover:bg-blue-50 dark:text-blue-400 dark:hover:bg-blue-950/50"
											title={$i18n.t('Progress and time of this work')}
											on:click={() => (detailFor = item.id)}>{$i18n.t('View details')}</button
										>
									{/if}
								</div>
								{#if tracker?.codes?.[item.id]}
									{@const minutes = tracker.codes[item.id].phut}
									<button
										type="button"
										class="-mx-1.5 mt-1 flex w-[calc(100%+0.75rem)] items-center gap-1.5 rounded-md px-1.5 py-1 text-left text-xs text-gray-500 hover:bg-gray-100 hover:text-gray-900 dark:text-gray-400 dark:hover:bg-gray-800 dark:hover:text-white"
										title={$i18n.t('See the time recorded, or log time')}
										on:click={() => (timeFor = item.id)}
									>
										<span class="grid w-5 shrink-0 place-items-center"
											><svg
												class="size-3.5"
												viewBox="0 0 24 24"
												fill="none"
												stroke="currentColor"
												stroke-width="2"
												stroke-linecap="round"
												stroke-linejoin="round"
												aria-hidden="true"><circle cx="12" cy="12" r="9" /><path d="M12 7v5l3 2" /></svg
											></span
										>
										<span class="flex-1">{$i18n.t('Time worked')}</span>
										<span
											class="tabular-nums {minutes
												? 'font-medium text-gray-900 dark:text-gray-100'
												: ''}"
											>{minutes ? longDuration(minutes, $i18n.t) : $i18n.t('Not recorded')}</span
										>
									</button>
								{/if}
								{#if item.chi_tiet?.length}
									<details class="mt-1.5 text-xs text-gray-600 dark:text-gray-300">
										<summary class="cursor-pointer select-none text-gray-500 dark:text-gray-400"
											>{$i18n.t('Details')} ({item.chi_tiet.length})</summary
										>
										<ul class="mt-1 list-disc space-y-0.5 pl-4 leading-snug">
											{#each item.chi_tiet as point}
												<li>{point}</li>
											{/each}
										</ul>
									</details>
								{/if}
								{#if item.vuong_mac}
									<div
										class="mt-2 rounded-lg bg-red-50 px-2 py-1 text-xs leading-snug text-red-700 dark:bg-red-950/50 dark:text-red-300"
									>
										{$i18n.t('Blocker')}: {item.vuong_mac}
									</div>
								{/if}
							</li>
						{/each}
					</ul>
				{:else}
					<div class="flex flex-col gap-2">
						{#each people as person (person.name)}
							<section
								class="flex flex-col gap-2 rounded-xl border border-gray-100 px-3 py-2.5 dark:border-gray-800"
							>
								<div class="flex items-center gap-2">
									<span
										class="grid size-6 shrink-0 place-items-center rounded-full text-[0.625rem] font-semibold text-white {avatarColor(
											person.name
										)}">{initial(person.name)}</span
									>
									<span
										class="min-w-0 flex-1 truncate text-[0.8125rem] font-medium text-gray-900 dark:text-gray-100"
										>{person.name}</span
									>
									<span class="shrink-0 text-xs text-gray-500">
										{$i18n.t('{{count}} items', { count: person.items.length })}
										{#if person.overdue}
											· <span class="text-red-600 dark:text-red-400"
												>{$i18n.t('{{count}} overdue', { count: person.overdue })}</span
											>
										{/if}
									</span>
								</div>
								<ul class="flex flex-col gap-1.5">
									{#each person.items as item (item.id ?? item.ten)}
										{@const tag = dueTag(item)}
										<li class="grid grid-cols-[1fr_4rem_auto] items-center gap-2 text-xs">
											<button
												type="button"
												class="truncate text-left text-gray-700 hover:text-gray-900 dark:text-gray-300 dark:hover:text-white"
												title={item.ten}
												on:click={() => showItem(item)}>{item.ten}</button
											>
											<div class="h-1 overflow-hidden rounded-full bg-gray-100 dark:bg-gray-800">
												<div
													class="h-full rounded-full transition-[width] duration-1000 ease-out {barColor(
														item
													)}"
													style="width: {barsReady ? (item.tien_do ?? 0) : 0}%"
												></div>
											</div>
											{#if isDone(item)}
												<span
													class="whitespace-nowrap rounded-full px-1.5 py-0.5 text-[0.625rem] {STATUS
														.hoan_thanh.pill}">{$i18n.t('Done')}</span
												>
											{:else if tag}
												<span
													class="whitespace-nowrap rounded-full px-1.5 py-0.5 text-[0.625rem] {tag.className}"
													>{tag.text}</span
												>
											{:else}
												<span class="text-[0.625rem] text-gray-400">—</span>
											{/if}
										</li>
									{/each}
								</ul>
							</section>
						{/each}
					</div>
				{/if}
			{/if}

			<!-- Secondary sections, collapsed by default -->
			{@const sections = [
				{ key: 'tong_quan', title: 'Overview', count: null, show: !!state.tong_quan },
				{
					key: 'rui_ro',
					title: 'Risks',
					count: state.rui_ro?.length ?? 0,
					show: !!state.rui_ro?.length
				},
				{
					key: 'quyet_dinh',
					title: 'Decisions',
					count: state.quyet_dinh?.length ?? 0,
					show: !!state.quyet_dinh?.length
				},
				{
					key: 'viec_tiep_theo',
					title: 'Next steps',
					count: state.viec_tiep_theo?.length ?? 0,
					show: !!state.viec_tiep_theo?.length
				}
			].filter((s) => s.show)}
			<div
				class="flex flex-col divide-y divide-gray-100 border-y border-gray-100 dark:divide-gray-800 dark:border-gray-800"
			>
				{#each sections as section (section.key)}
					<div>
						<button
							type="button"
							class="flex w-full items-center gap-2 px-1 py-2.5 text-left text-[0.8125rem] font-medium text-gray-800 hover:text-gray-950 dark:text-gray-200 dark:hover:text-white"
							aria-expanded={!!expanded[section.key]}
							on:click={() => toggle(section.key)}
						>
							<svg
								class="size-3 text-gray-400 transition-transform {expanded[section.key]
									? 'rotate-90'
									: ''}"
								viewBox="0 0 24 24"
								fill="none"
								stroke="currentColor"
								stroke-width="2.4"
								aria-hidden="true"><path d="M9 6l6 6-6 6" /></svg
							>
							{$i18n.t(section.title)}
							{#if section.count !== null}
								<span class="ml-auto text-xs font-normal text-gray-500">{section.count}</span>
							{/if}
						</button>
						{#if expanded[section.key]}
							<div
								class="px-1 pb-3 text-[0.8125rem] leading-relaxed"
								transition:slide={{ duration: 150 }}
							>
								{#if section.key === 'tong_quan'}
									<p class="text-gray-700 dark:text-gray-300">{state.tong_quan}</p>
								{:else if section.key === 'rui_ro'}
									<ul class="flex flex-col gap-1.5">
										{#each state.rui_ro as entry}
											{@const risk = RISK[entry.muc_do ?? 'trung_binh'] ?? RISK.trung_binh}
											<li class="grid grid-cols-[auto_1fr] items-baseline gap-2">
												<span
													class="whitespace-nowrap rounded-full px-1.5 py-0.5 text-[0.625rem] font-medium {risk.className}"
													>{$i18n.t(risk.label)}</span
												>
												<span class="text-gray-700 dark:text-gray-300">{entry.noi_dung}</span>
											</li>
										{/each}
									</ul>
								{:else if section.key === 'quyet_dinh'}
									<ul
										class="ml-1.5 flex flex-col gap-2.5 border-l-2 border-gray-100 pl-3.5 dark:border-gray-800"
									>
										{#each state.quyet_dinh as entry}
											<li class="relative text-gray-700 dark:text-gray-300">
												<span
													class="absolute -left-[1.3rem] top-1.5 size-2.5 rounded-full border-2 border-gray-300 bg-white dark:border-gray-600 dark:bg-gray-900"
												></span>
												{#if entry.ngay}
													<div class="text-[0.6875rem] tabular-nums text-gray-500">
														{dayjs(entry.ngay).format('DD/MM/YYYY')}
													</div>
												{/if}
												{entry.noi_dung}
											</li>
										{/each}
									</ul>
								{:else if section.key === 'viec_tiep_theo'}
									<ul class="flex flex-col gap-1.5">
										{#each state.viec_tiep_theo as entry}
											<li
												class="grid grid-cols-[0.875rem_1fr] gap-2 text-gray-700 dark:text-gray-300"
											>
												<span
													class="mt-1 size-3.5 rounded border-[1.5px] border-gray-300 dark:border-gray-600"
												></span>
												<span>
													{entry.noi_dung}
													{#if entry.phu_trach?.length || entry.han}
														<span class="text-xs text-gray-500">
															({[
																entry.phu_trach?.join(', '),
																entry.han ? dayjs(entry.han).format('DD/MM/YYYY') : ''
															]
																.filter(Boolean)
																.join(' · ')})
														</span>
													{/if}
												</span>
											</li>
										{/each}
									</ul>
								{/if}
							</div>
						{/if}
					</div>
				{/each}

				{#if archive.length}
					<div>
						<button
							type="button"
							class="flex w-full items-center gap-2 px-1 py-2.5 text-left text-[0.8125rem] font-medium text-gray-800 hover:text-gray-950 dark:text-gray-200 dark:hover:text-white"
							aria-expanded={!!expanded.archive}
							on:click={() => toggle('archive')}
						>
							<svg
								class="size-3 text-gray-400 transition-transform {expanded.archive
									? 'rotate-90'
									: ''}"
								viewBox="0 0 24 24"
								fill="none"
								stroke="currentColor"
								stroke-width="2.4"
								aria-hidden="true"><path d="M9 6l6 6-6 6" /></svg
							>
							{$i18n.t('Closed / cancelled')}
							<span class="ml-auto text-xs font-normal text-gray-500">{archive.length}</span>
						</button>
						{#if expanded.archive}
							<ul class="flex flex-col gap-2 px-1 pb-3" transition:slide={{ duration: 150 }}>
								{#each archive as entry (entry.id)}
									<li class="flex items-start justify-between gap-2 text-xs">
										<div class="min-w-0">
											<div
												class="break-words {entry.archive_kind !== 'dong'
													? 'text-gray-500 line-through decoration-gray-400 dark:text-gray-400'
													: 'text-gray-700 dark:text-gray-300'}"
											>
												{entry.ten}
											</div>
											<div class="mt-0.5 flex flex-wrap items-center gap-1.5 text-gray-400">
												<span
													class="rounded-full px-1.5 py-px text-[0.625rem] {entry.archive_kind !==
													'dong'
														? STATUS.bi_chan.pill
														: STATUS.hoan_thanh.pill}"
												>
													{entry.archive_kind === 'huy'
														? `✕ ${$i18n.t('Cancelled')}`
														: entry.archive_kind === 'xoa'
															? `🗑 ${$i18n.t('Deleted (not real work)')}`
															: `✓ ${$i18n.t('Completed (closed)')}`}
												</span>
												{fromNs(entry.archived_at)}
												{#if entry.phu_trach?.length}· {entry.phu_trach.join(', ')}{/if}
											</div>
										</div>
										{#if manageEdits}
											<button
												type="button"
												class="shrink-0 rounded-md px-1.5 py-0.5 text-gray-600 hover:bg-gray-100 hover:text-gray-900 disabled:opacity-50 dark:text-gray-300 dark:hover:bg-gray-800 dark:hover:text-white"
												disabled={busy}
												on:click={() => reopen(entry.id)}
											>
												{$i18n.t('Reopen')}
											</button>
										{/if}
									</li>
								{/each}
							</ul>
						{/if}
					</div>
				{/if}

				<div>
					<button
						type="button"
						class="flex w-full items-center gap-2 px-1 py-2.5 text-left text-[0.8125rem] font-medium text-gray-800 hover:text-gray-950 dark:text-gray-200 dark:hover:text-white"
						aria-expanded={!!expanded.history}
						on:click={() => toggle('history')}
					>
						<svg
							class="size-3 text-gray-400 transition-transform {expanded.history
								? 'rotate-90'
								: ''}"
							viewBox="0 0 24 24"
							fill="none"
							stroke="currentColor"
							stroke-width="2.4"
							aria-hidden="true"><path d="M9 6l6 6-6 6" /></svg
						>
						{$i18n.t('Update history')}
						<span class="ml-auto text-xs font-normal text-gray-500">{$i18n.t('30 days')}</span>
					</button>
					{#if expanded.history}
						<ul
							class="mb-3 ml-2.5 flex flex-col gap-2.5 border-l-2 border-gray-100 pl-3.5 dark:border-gray-800"
							transition:slide={{ duration: 150 }}
						>
							{#each items as entry}
								<li class="relative text-xs">
									<span
										class="absolute -left-[1.3rem] top-1 size-2.5 rounded-full border-2 border-gray-300 bg-white dark:border-gray-600 dark:bg-gray-900"
									></span>
									<div class="tabular-nums text-gray-500">
										{fromNs(entry.period_end)}
										{#if entry.created_at && entry.created_at - entry.period_end > 15 * 60 * 1e9}
											<span class="text-gray-400"
												>· {$i18n.t('summarized {{time}}', {
													time: fromNs(entry.created_at)
												})}</span
											>
										{/if}
									</div>
									<div class="text-gray-700 dark:text-gray-300">{entry.summary}</div>
								</li>
							{:else}
								<li class="text-xs text-gray-500">{$i18n.t('No updates in the last 30 days')}</li>
							{/each}
						</ul>
					{/if}
				</div>
			</div>
		{/if}
	</div>
</div>

{#if assignFor && team}
	<div
		class="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4"
		role="presentation"
		on:click|self={() => (assignFor = null)}
	>
		<div
			class="flex max-h-[80vh] w-full max-w-sm flex-col gap-3 rounded-2xl bg-white p-4 text-sm shadow-xl dark:bg-gray-900"
			role="dialog"
			aria-modal="true"
			aria-label={$i18n.t('Assign owner')}
		>
			<div class="font-medium text-gray-900 dark:text-gray-100">{$i18n.t('Assign owner')}</div>
			<div class="text-xs text-gray-500">{assignFor.ten}</div>
			<div class="flex flex-col gap-1 overflow-y-auto">
				{#each team.members.filter((m) => !m.left) as member (member.id)}
					<label
						class="flex items-center gap-2 rounded-lg px-2 py-1 hover:bg-gray-50 dark:hover:bg-gray-800"
					>
						<input
							type="checkbox"
							checked={assignIds.includes(member.id)}
							on:change={(e) =>
								(assignIds = e.currentTarget.checked
									? [...assignIds, member.id]
									: assignIds.filter((i) => i !== member.id))}
						/>
						<span class="text-gray-800 dark:text-gray-200">{member.name}</span>
						<span class="truncate text-[0.6875rem] text-gray-400">{member.email}</span>
					</label>
				{/each}
			</div>
			{#if unlinkedName(assignFor) && assignIds.length === 1 && !sharedName(unlinkedName(assignFor))}
				<label class="flex items-center gap-2 text-xs text-gray-600 dark:text-gray-300">
					<input type="checkbox" bind:checked={assignRemember} />
					{$i18n.t('From now on, "{{name}}" in this channel means this person', {
						name: unlinkedName(assignFor)
					})}
				</label>
			{/if}
			<div class="flex justify-end gap-2">
				<button type="button" class="px-3 py-1.5 text-gray-500" on:click={() => (assignFor = null)}
					>{$i18n.t('Cancel')}</button
				>
				<button
					type="button"
					class="rounded-lg bg-gray-900 px-3 py-1.5 text-white disabled:opacity-50 dark:bg-white dark:text-gray-900"
					disabled={busy || !assignIds.length}
					on:click={saveAssign}>{$i18n.t('Save')}</button
				>
			</div>
		</div>
	</div>
{/if}

{#if dueFor}
	<div
		class="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4"
		role="presentation"
		on:click|self={() => (dueFor = null)}
	>
		<div
			class="flex w-full max-w-sm flex-col gap-3 rounded-2xl bg-white p-4 text-sm shadow-xl dark:bg-gray-900"
			role="dialog"
			aria-modal="true"
			aria-label={$i18n.t('Set due date')}
		>
			<div class="font-medium text-gray-900 dark:text-gray-100">{$i18n.t('Set due date')}</div>
			<div class="text-xs text-gray-500">{dueFor.ten}</div>
			<input
				type="date"
				class="rounded-lg border border-gray-200 bg-transparent px-2 py-1.5 text-gray-900 dark:border-gray-700 dark:text-gray-100"
				bind:value={dueValue}
			/>
			<div class="flex justify-end gap-2">
				{#if dueFor.han}
					<button
						type="button"
						class="mr-auto px-2 py-1.5 text-xs text-red-600 dark:text-red-400"
						disabled={busy}
						on:click={() => {
							dueValue = '';
							saveDue();
						}}>{$i18n.t('Clear due date')}</button
					>
				{/if}
				<button type="button" class="px-3 py-1.5 text-gray-500" on:click={() => (dueFor = null)}
					>{$i18n.t('Cancel')}</button
				>
				<button
					type="button"
					class="rounded-lg bg-gray-900 px-3 py-1.5 text-white disabled:opacity-50 dark:bg-white dark:text-gray-900"
					disabled={busy || !dueValue}
					on:click={saveDue}>{$i18n.t('Save')}</button
				>
			</div>
		</div>
	</div>
{/if}

<ConfirmDialog
	bind:show={showConfirm}
	title={confirm?.kind === 'cancel'
		? $i18n.t('Cancel work item')
		: confirm?.kind === 'delete'
			? $i18n.t('Delete work item')
			: $i18n.t('Close completed items')}
	message={confirm?.kind === 'cancel'
		? $i18n.t(
				'Cancel "{{name}}"? It leaves the progress panel and reports; you can reopen it later.',
				{
					name: confirm.item.ten
				}
			)
		: confirm?.kind === 'delete'
			? $i18n.t(
					'Delete "{{name}}"? Use this when it is not real work (read wrongly): it leaves the progress and reports and is not read again as work; you can reopen it later.',
					{ name: confirm.item.ten }
				)
			: $i18n.t(
				'Close {{count}} completed items? They leave the progress panel and reports; you can reopen them later.',
				{ count: completedCount }
			)}
	onConfirm={() => {
		// The dialog closes before calling this, so read the pending action here, then clear it.
		const pending = confirm;
		confirm = null;
		if (pending?.kind === 'cancel') cancelItem(pending.item);
		else if (pending?.kind === 'delete') deleteItem(pending.item);
		else if (pending?.kind === 'close-done') closeDone();
	}}
	on:cancel={() => (confirm = null)}
/>

{#if detailFor}
	{@const open = all.find((i) => i.id === detailFor)}
	<WorkDetailModal
		channelId={channel.id}
		itemId={detailFor}
		version={detailVersion}
		onEdit={open && canEditItem(open) ? () => (editFor = open) : null}
		paused={!!editFor}
		onChanged={async () => {
			await load();
			detailVersion += 1;
		}}
		onClose={() => (detailFor = null)}
	/>
{/if}

{#if editFor}
	<ItemEditModal
		channelId={channel.id}
		item={editFor === 'new' ? null : editFor}
		reportOnly={editFor !== 'new' && !manageEdits}
		members={(team?.members ?? []).filter(
			(m) => !m.left && (manageEdits || m.id === $user?.id)
		)}
		onClose={() => (editFor = null)}
		onSaved={async () => {
			await load();
			detailVersion += 1;
		}}
	/>
{/if}

{#if timeFor}
	<WorkTimeModal
		channelId={channel.id}
		itemId={timeFor}
		onChanged={load}
		onClose={() => (timeFor = null)}
	/>
{/if}

{#if showEditLog}
	<EditLogModal channelId={channel.id} onClose={() => (showEditLog = false)} onChanged={load} />
{/if}
