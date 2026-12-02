<script lang="ts">
	import { getContext, onDestroy, onMount } from 'svelte';
	import { toast } from 'svelte-sonner';
	import DOMPurify from 'dompurify';

	import { WEBUI_NAME, mobile, settings, showSidebar, user } from '$lib/stores';
	import { updateUserSettings } from '$lib/apis/users';
	import {
		createRemindSchedule,
		deleteRemindSchedule,
		getRemindAccess,
		getRemindChannel,
		getRemindChannels,
		getRemindGroups,
		getRemindReceived,
		getRemindSchedules,
		previewRemind,
		searchRemindPeople,
		testRemindSchedule,
		updateRemindSchedule,
		type RemindAccess,
		type RemindChannel,
		type RemindConfig,
		type RemindPreview,
		type RemindSchedule
	} from '$lib/apis/reminders';

	import Tooltip from '$lib/components/common/Tooltip.svelte';
	import Spinner from '$lib/components/common/Spinner.svelte';
	import Switch from '$lib/components/common/Switch.svelte';
	import ConfirmDialog from '$lib/components/common/ConfirmDialog.svelte';
	import SidebarIcon from '$lib/components/icons/Sidebar.svelte';

	const i18n: any = getContext('i18n');

	// t('Once') t('Daily') t('Weekly') t('Monthly')
	const FREQUENCIES: [RemindConfig['timing']['frequency'], string][] = [
		['once', 'Once'],
		['daily', 'Daily'],
		['weekly', 'Weekly'],
		['monthly', 'Monthly']
	];
	const WEEKDAYS = ['T2', 'T3', 'T4', 'T5', 'T6', 'T7', 'CN'];
	const MAX_TIMES = 3;

	let access: RemindAccess | null = null;
	let loading = true;
	let tab: 'mine' | 'received' = 'mine';

	// ---- maker
	let schedules: RemindSchedule[] = [];
	let allChannels: { id: string; name: string; members: number; joined?: boolean }[] = [];
	let views: Record<string, RemindChannel> = {};
	let form: { id: string | null; name: string; enabled: boolean; config: RemindConfig } | null = null;
	let saving = false;
	let testing = false;
	let confirmDelete = false;
	let adding = false;
	let channelFilter = '';
	let pickFor: string | null = null; // channel id whose "+ Add person" list is open
	let preview: RemindPreview | null = null;
	let previewError = '';
	let previewTab: 'telegram' | 'email' | 'notify' = 'telegram';
	let previewTimer: ReturnType<typeof setTimeout> | null = null;
	// admins: anybody, user groups
	let peopleQuery = '';
	let peopleResults: { id: string; name: string; email: string }[] = [];
	let peopleNames: Record<string, string> = {};
	let groups: { id: string; name: string; members: number | null }[] = [];

	// ---- receiving
	let received: Awaited<ReturnType<typeof getRemindReceived>> | null = null;

	const today = () => new Date(Date.now() + 7 * 3600_000).toISOString().slice(0, 10);

	const blank = (): RemindConfig => ({
		targets: [],
		people: [],
		groups: [],
		include_admins: false,
		copy_me: false,
		title: '',
		body: '',
		with_due: true,
		timing: { frequency: 'weekly', date: today(), weekdays: [4], month_day: 1, times: ['15:00'], skip_holidays: true },
		via: { notify: true, email: !!access?.email, telegram: !!(access?.telegram && access?.telegram_ready) }
	});

	const load = async () => {
		loading = true;
		try {
			access = await getRemindAccess(localStorage.token);
			const tasks: Promise<any>[] = [getRemindReceived(localStorage.token).then((r) => (received = r))];
			if (access.can_create) {
				tasks.push(getRemindSchedules(localStorage.token).then((r) => (schedules = r)));
				tasks.push(getRemindChannels(localStorage.token).then((r) => (allChannels = r)));
				if (access.is_admin) tasks.push(getRemindGroups(localStorage.token).then((r) => (groups = r)).catch(() => []));
			} else {
				tab = 'received';
			}
			await Promise.all(tasks);
			if (access.can_create && schedules.length && !form) edit(schedules[0]);
		} catch (e: any) {
			toast.error(e?.detail ?? String(e));
		} finally {
			loading = false;
		}
	};

	const loadView = async (channelId: string) => {
		if (views[channelId]) return;
		try {
			views = { ...views, [channelId]: await getRemindChannel(localStorage.token, channelId) };
		} catch (e: any) {
			toast.error(e?.detail ?? String(e));
		}
	};

	const edit = (schedule: RemindSchedule | null) => {
		form = schedule
			? { id: schedule.id, name: schedule.name, enabled: schedule.enabled, config: structuredClone(schedule.config) }
			: { id: null, name: '', enabled: true, config: blank() };
		for (const target of form.config.targets) loadView(target.channel_id);
		for (const id of form.config.people) if (!peopleNames[id]) peopleNames[id] = id;
		preview = null;
		refresh();
	};

	const refresh = () => {
		if (previewTimer) clearTimeout(previewTimer);
		previewTimer = setTimeout(runPreview, 600);
	};

	const runPreview = async () => {
		if (!form) return;
		if (!form.config.title.trim() || !form.config.body.trim() || !hasRecipients(form.config)) {
			preview = null;
			previewError = '';
			return;
		}
		try {
			preview = await previewRemind(localStorage.token, form.config);
			previewError = '';
		} catch (e: any) {
			previewError = e?.detail ?? String(e);
		}
	};

	const hasRecipients = (config: RemindConfig) =>
		config.targets.length > 0 || config.people.length > 0 || config.groups.length > 0 || config.copy_me;

	// ---- 1. whom
	const addChannel = async (channelId: string) => {
		if (!form || form.config.targets.some((t) => t.channel_id === channelId)) return;
		form.config.targets = [...form.config.targets, { channel_id: channelId, mode: 'all', user_ids: [], roles: [] }];
		adding = false;
		channelFilter = '';
		await loadView(channelId);
		refresh();
	};

	const addAllChannels = async () => {
		if (!form) return;
		// Only the channels the user is in: an administrator may remind any channel, but adds the others one by one.
		const missing = allChannels.filter((c) => c.joined !== false && !form!.config.targets.some((t) => t.channel_id === c.id));
		form.config.targets = [
			...form.config.targets,
			...missing.map((c) => ({ channel_id: c.id, mode: 'all' as const, user_ids: [], roles: [] }))
		];
		adding = false;
		refresh();
		// Members and roles are read a few channels at a time (only needed to show counts and pick people).
		for (let i = 0; i < missing.length; i += 5) {
			await Promise.all(missing.slice(i, i + 5).map((c) => loadView(c.id)));
		}
	};

	const removeAllChannels = () => {
		if (!form) return;
		form.config.targets = [];
		refresh();
	};

	const removeTarget = (channelId: string) => {
		if (!form) return;
		form.config.targets = form.config.targets.filter((t) => t.channel_id !== channelId);
		refresh();
	};

	const setMode = (channelId: string, mode: 'all' | 'pick' | 'roles') => {
		if (!form) return;
		form.config.targets = form.config.targets.map((t) => (t.channel_id === channelId ? { ...t, mode } : t));
		refresh();
	};

	const togglePerson = (channelId: string, userId: string) => {
		if (!form) return;
		form.config.targets = form.config.targets.map((t) =>
			t.channel_id === channelId
				? { ...t, user_ids: t.user_ids.includes(userId) ? t.user_ids.filter((i) => i !== userId) : [...t.user_ids, userId] }
				: t
		);
		refresh();
	};

	const toggleRole = (channelId: string, key: string) => {
		if (!form) return;
		form.config.targets = form.config.targets.map((t) =>
			t.channel_id === channelId
				? { ...t, roles: t.roles.includes(key) ? t.roles.filter((r) => r !== key) : [...t.roles, key] }
				: t
		);
		refresh();
	};

	const wholeChannelCount = (view: RemindChannel | undefined) =>
		view ? view.members.filter((m) => (form?.config.include_admins || !m.is_admin) && m.id !== $user?.id).length : 0;

	const roleCount = (view: RemindChannel | undefined, keys: string[]) => {
		if (!view) return 0;
		const ids = new Set(view.roles.filter((r) => keys.includes(r.key)).flatMap((r) => r.ids));
		return view.members.filter((m) => ids.has(m.id) && (form?.config.include_admins || !m.is_admin) && m.id !== $user?.id).length;
	};

	let peopleTimer: ReturnType<typeof setTimeout> | null = null;
	const searchPeople = () => {
		if (peopleTimer) clearTimeout(peopleTimer);
		peopleTimer = setTimeout(async () => {
			peopleResults = peopleQuery.trim() ? await searchRemindPeople(localStorage.token, peopleQuery.trim()).catch(() => []) : [];
		}, 300);
	};

	const addPerson = (person: { id: string; name: string }) => {
		if (!form || form.config.people.includes(person.id)) return;
		peopleNames[person.id] = person.name;
		form.config.people = [...form.config.people, person.id];
		peopleQuery = '';
		peopleResults = [];
		refresh();
	};

	const removePerson = (id: string) => {
		if (!form) return;
		form.config.people = form.config.people.filter((p) => p !== id);
		refresh();
	};

	const setFrequency = (value: RemindConfig['timing']['frequency']) => {
		if (!form) return;
		form.config.timing.frequency = value;
		refresh();
	};

	const toggleGroup = (id: string) => {
		if (!form) return;
		form.config.groups = form.config.groups.includes(id) ? form.config.groups.filter((g) => g !== id) : [...form.config.groups, id];
		refresh();
	};

	// ---- 3. when
	const toggleWeekday = (day: number) => {
		if (!form) return;
		const days = form.config.timing.weekdays;
		form.config.timing.weekdays = days.includes(day) ? days.filter((d) => d !== day) : [...days, day].sort();
		refresh();
	};

	const addTime = () => {
		if (!form || form.config.timing.times.length >= MAX_TIMES) return;
		form.config.timing.times = [...form.config.timing.times, '09:00'];
		refresh();
	};

	const removeTime = (index: number) => {
		if (!form || form.config.timing.times.length <= 1) return;
		form.config.timing.times = form.config.timing.times.filter((_, i) => i !== index);
		refresh();
	};

	// ---- save
	const save = async () => {
		if (!form) return;
		saving = true;
		try {
			const payload = { name: form.name.trim() || form.config.title.trim(), enabled: form.enabled, config: form.config };
			const saved = form.id
				? await updateRemindSchedule(localStorage.token, form.id, payload)
				: await createRemindSchedule(localStorage.token, payload);
			schedules = form.id ? schedules.map((s) => (s.id === saved.id ? saved : s)) : [...schedules, saved];
			form = { ...form, id: saved.id, name: saved.name };
			toast.success($i18n.t('Reminder saved'));
		} catch (e: any) {
			toast.error(e?.detail ?? String(e));
		} finally {
			saving = false;
		}
	};

	const remove = async () => {
		if (!form?.id) return;
		try {
			await deleteRemindSchedule(localStorage.token, form.id);
			schedules = schedules.filter((s) => s.id !== form!.id);
			form = null;
			if (schedules.length) edit(schedules[0]);
		} catch (e: any) {
			toast.error(e?.detail ?? String(e));
		}
	};

	const test = async () => {
		if (!form) return;
		if (!form.id) {
			await save();
			if (!form?.id) return;
		}
		testing = true;
		try {
			const result = await testRemindSchedule(localStorage.token, form.id);
			const ways = ['notify', 'email', 'telegram'].filter((k) => result[k]).map((k) => wayLabel(k));
			if (ways.length) toast.success($i18n.t('Test sent to you by {{ways}}', { ways: ways.join(', ') }));
			for (const line of [...(result.skipped ?? []), ...(result.errors ?? [])]) toast.error(line);
		} catch (e: any) {
			toast.error(e?.detail ?? String(e));
		} finally {
			testing = false;
		}
	};

	// ---- receiving
	const savePref = async (key: string, value: boolean) => {
		try {
			const next = { ...$settings, [key]: value };
			await updateUserSettings(localStorage.token, { ui: next });
			settings.set(next);
		} catch (e: any) {
			toast.error(e?.detail ?? String(e));
		}
	};

	const wayLabel = (key: string) =>
		key === 'notify' ? $i18n.t('Notification') : key === 'email' ? 'Email' : 'Telegram';
	const viaText = (via: { notify: boolean; email: boolean; telegram: boolean }) =>
		(['notify', 'email', 'telegram'] as const).filter((k) => via?.[k]).map(wayLabel).join(' · ');
	const fmt = (ns: number | null) =>
		ns
			? new Date(ns / 1e6).toLocaleString('vi-VN', {
					weekday: 'long',
					day: '2-digit',
					month: '2-digit',
					year: 'numeric',
					hour: '2-digit',
					minute: '2-digit'
				})
			: '—';
	const short = (ns: number | null) =>
		ns ? new Date(ns / 1e6).toLocaleString('vi-VN', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' }) : '—';
	const channelName = (id: string) => allChannels.find((c) => c.id === id)?.name ?? views[id]?.name ?? id;

	$: shownChannels = allChannels.filter(
		(c) => !form?.config.targets.some((t) => t.channel_id === c.id) && (!channelFilter || c.name.toLowerCase().includes(channelFilter.toLowerCase()))
	);
	$: remaining = allChannels.filter((c) => c.joined !== false && !form?.config.targets.some((t) => t.channel_id === c.id)).length;
	$: several = (preview?.people ?? []).filter((p) => p.channels.length > 1);
	$: notLinked = (preview?.people ?? []).filter((p) => !p.telegram);

	onMount(load);
	onDestroy(() => previewTimer && clearTimeout(previewTimer));
</script>

<svelte:head>
	<title>{$i18n.t('Scheduled reminders')} / {$WEBUI_NAME}</title>
</svelte:head>

<div
	class="flex flex-col w-full h-screen max-h-[100dvh] transition-width duration-200 ease-in-out {$showSidebar
		? 'md:max-w-[calc(100%-var(--sidebar-width))]'
		: ''} max-w-full"
>
	<nav class="px-1.5 pt-1.5 pb-2 md:px-3 md:pt-2 drag-region select-none shrink-0">
		<div class="flex items-center gap-1">
			{#if $mobile}
				<div class="{$showSidebar ? 'md:hidden' : ''} flex flex-none items-center self-start">
					<Tooltip content={$showSidebar ? $i18n.t('Close Sidebar') : $i18n.t('Open Sidebar')}>
						<button
							class="cursor-pointer flex rounded-lg hover:bg-gray-100 dark:hover:bg-gray-850 transition"
							aria-label={$showSidebar ? $i18n.t('Close Sidebar') : $i18n.t('Open Sidebar')}
							on:click={() => showSidebar.set(!$showSidebar)}
						>
							<div class="self-center p-1.5"><SidebarIcon className="size-4" /></div>
						</button>
					</Tooltip>
				</div>
			{/if}
			<div class="flex w-full flex-wrap items-center justify-between gap-2 py-1 px-1">
				<div class="text-sm text-gray-500 dark:text-gray-400 truncate">
					{$WEBUI_NAME} /
					<span class="text-gray-900 dark:text-gray-100">{$i18n.t('Scheduled reminders')}</span>
				</div>
				<div class="flex items-center gap-2">
					{#if access?.can_create}
						<div role="tablist" class="flex rounded-lg bg-gray-100 p-0.5 text-xs dark:bg-gray-850">
							<button role="tab" aria-selected={tab === 'mine'} class="rounded-md px-2.5 py-1 {tab === 'mine' ? 'bg-white font-medium shadow-sm dark:bg-gray-900' : 'text-gray-500'}" on:click={() => (tab = 'mine')}>{$i18n.t('My reminders')}</button>
							<button role="tab" aria-selected={tab === 'received'} class="rounded-md px-2.5 py-1 {tab === 'received' ? 'bg-white font-medium shadow-sm dark:bg-gray-900' : 'text-gray-500'}" on:click={() => (tab = 'received')}>{$i18n.t('Reminders I receive')}</button>
						</div>
					{/if}
					{#if access?.can_create && tab === 'mine'}
						<button
							type="button"
							class="shrink-0 rounded-xl bg-black px-3 py-1.5 text-xs font-medium text-white transition hover:bg-gray-900 disabled:opacity-50 dark:bg-white dark:text-black dark:hover:bg-gray-100"
							disabled={schedules.length >= (access?.max_schedules ?? 0)}
							on:click={() => edit(null)}
						>
							+ {$i18n.t('New reminder')}
						</button>
					{/if}
				</div>
			</div>
		</div>
	</nav>

	<div class="flex-1 overflow-y-auto">
		<div class="mx-auto flex max-w-[1240px] flex-col gap-5 px-4 pb-16 md:px-6">
			{#if loading}
				<div class="flex justify-center py-16"><Spinner className="size-5" /></div>
			{:else if !access?.enabled}
				<p class="py-16 text-center text-sm text-gray-500">{$i18n.t('Scheduled reminders are switched off by the administrator.')}</p>
			{:else if tab === 'mine' && access.can_create}
				<p class="text-sm text-gray-500">
					{$i18n.t('Remind the members of the channels you own or manage: whom, what, when, and by which way.')}
				</p>
				<div class="flex flex-wrap items-start gap-5">
					<!-- list -->
					<aside class="flex min-w-0 max-w-[320px] flex-[1_1_260px] flex-col gap-2.5">
						<div class="text-xs font-semibold uppercase tracking-wide text-gray-500">
							{$i18n.t('Your reminders ({{count}})', { count: schedules.length })}
						</div>
						{#each schedules as s (s.id)}
							<button
								type="button"
								class="flex flex-col gap-1.5 rounded-xl border bg-white p-3.5 text-left dark:bg-gray-900 {form?.id === s.id ? 'border-gray-900 dark:border-gray-100' : 'border-gray-100 dark:border-gray-800'}"
								on:click={() => edit(s)}
							>
								<span class="flex items-center justify-between gap-2">
									<span class="text-sm font-semibold">{s.name}</span>
									<span class="rounded-full px-2 py-0.5 text-[11px] {s.enabled ? 'bg-green-50 text-green-700 dark:bg-green-950/40 dark:text-green-400' : 'bg-gray-100 text-gray-600 dark:bg-gray-800'}">
										{s.enabled ? $i18n.t('On') : $i18n.t('Paused')}
									</span>
								</span>
								<span class="text-xs text-gray-600 dark:text-gray-400">{s.when}{s.channel_names.length ? ` · ${$i18n.t('{{count}} channels', { count: s.channel_names.length })}` : ''}</span>
								{#if s.channel_names.length}
									<span class="truncate text-xs text-gray-600 dark:text-gray-400">
										{s.channel_names.slice(0, 2).map((n) => `#${n}`).join(', ')}{s.channel_names.length > 2 ? `, +${s.channel_names.length - 2}` : ''}
									</span>
								{/if}
								<span class="text-[11px] text-gray-500">{viaText(s.config.via)}</span>
							</button>
						{:else}
							<p class="text-xs text-gray-500">{$i18n.t('No reminder yet. Press New reminder.')}</p>
						{/each}
						<div class="mt-2 text-xs font-semibold uppercase tracking-wide text-gray-500">{$i18n.t('Automatic reminders of the system')}</div>
						<div class="flex flex-col gap-1.5 rounded-xl border border-dashed border-gray-200 bg-white p-3.5 dark:border-gray-700 dark:bg-gray-900">
							<span class="text-sm font-semibold">{$i18n.t('Due date reminders')}</span>
							<span class="text-xs text-gray-600 dark:text-gray-400">{$i18n.t('Every day · each person’s work due soon, from the progress tables')}</span>
							<span class="text-[11px] text-gray-500">{$i18n.t('Set by the administrator. Turn it on or off for yourself in Settings → Notifications.')}</span>
						</div>
					</aside>

					<!-- form -->
					{#if form}
						<main class="flex min-w-0 flex-[999_1_520px] flex-col rounded-2xl border border-gray-100 bg-white dark:border-gray-800 dark:bg-gray-900">
							<div class="flex flex-wrap items-end justify-between gap-3 border-b border-gray-100 px-5 py-4 dark:border-gray-800">
								<label class="flex min-w-[240px] flex-1 flex-col gap-1.5 text-xs font-medium text-gray-600">
									{$i18n.t('Reminder name')}
									<input class="h-10 rounded-xl border border-gray-200 bg-transparent px-3 text-[15px] font-semibold text-gray-900 outline-none dark:border-gray-700 dark:text-gray-100" bind:value={form.name} placeholder={form.config.title || $i18n.t('e.g. Weekly report')} />
								</label>
								<label class="flex h-10 items-center gap-2 text-sm">
									<Switch bind:state={form.enabled} ariaLabel={$i18n.t('On')} />
									{form.enabled ? $i18n.t('On') : $i18n.t('Paused')}
								</label>
							</div>

							<!-- 1. whom -->
							<section class="flex flex-col gap-3 border-b border-gray-100 px-5 py-4 dark:border-gray-800">
								<h2 class="text-sm font-semibold">1. {$i18n.t('Remind whom')}</h2>
								<span class="text-xs text-gray-500">
									{access.is_admin
										? $i18n.t('Add channels, then choose the recipients in each channel. As an administrator you can also add anybody or user groups below.')
										: $i18n.t('Add channels, then choose the recipients in each channel. Only the channels you own or manage can be added.')}
								</span>
								{#each form.config.targets as target (target.channel_id)}
									{@const view = views[target.channel_id]}
									<div class="flex flex-col gap-2.5 rounded-xl border border-gray-100 p-3 dark:border-gray-800">
										<div class="flex flex-wrap items-center justify-between gap-2">
											<span class="text-sm font-semibold">
												#{channelName(target.channel_id)}
												{#if view}<span class="text-xs font-normal text-gray-500">· {$i18n.t('{{count}} members', { count: view.members.length })}</span>{/if}
											</span>
											<span class="flex items-center gap-2">
												<span role="radiogroup" aria-label={$i18n.t('Recipients in #{{name}}', { name: channelName(target.channel_id) })} class="inline-flex gap-0.5 rounded-lg bg-gray-100 p-0.5 text-xs dark:bg-gray-850">
													{#each [['all', $i18n.t('Whole channel')], ['pick', $i18n.t('Pick people')], ['roles', $i18n.t('By role')]] as [mode, label]}
														<button type="button" role="radio" aria-checked={target.mode === mode} class="h-7 rounded-md px-2.5 {target.mode === mode ? 'bg-white font-semibold shadow-sm dark:bg-gray-900' : 'text-gray-500'}" on:click={() => setMode(target.channel_id, mode)}>{label}</button>
													{/each}
												</span>
												<button type="button" class="size-7 rounded-lg text-gray-500 hover:bg-gray-100 dark:hover:bg-gray-850" aria-label={$i18n.t('Remove #{{name}}', { name: channelName(target.channel_id) })} on:click={() => removeTarget(target.channel_id)}>×</button>
											</span>
										</div>
										{#if !view}
											<span class="flex items-center gap-2 text-xs text-gray-500"><Spinner className="size-3" />{$i18n.t('Loading members…')}</span>
										{:else if target.mode === 'all'}
											<span class="text-xs text-gray-600 dark:text-gray-400">
												{form.config.include_admins
													? $i18n.t('Reminds {{count}} people: every member.', { count: wholeChannelCount(view) })
													: $i18n.t('Reminds {{count}} people: every member except administrators.', { count: wholeChannelCount(view) })}
											</span>
										{:else if target.mode === 'pick'}
											<div class="flex flex-wrap items-center gap-1.5">
												{#each view.members.filter((m) => target.user_ids.includes(m.id)) as m (m.id)}
													<span class="inline-flex items-center gap-1.5 rounded-full border border-gray-200 px-2.5 py-1 text-xs dark:border-gray-700">
														{m.name}
														<span class="text-[11px] {m.telegram ? 'text-green-700' : 'text-amber-700'}">{m.telegram ? 'Telegram' : $i18n.t('no Telegram')}</span>
														<button type="button" class="text-gray-400 hover:text-red-600" aria-label={$i18n.t('Remove')} on:click={() => togglePerson(target.channel_id, m.id)}>×</button>
													</span>
												{/each}
												<span class="relative">
													<button type="button" class="h-7 rounded-full border border-dashed border-gray-300 px-2.5 text-xs dark:border-gray-600" on:click={() => (pickFor = pickFor === target.channel_id ? null : target.channel_id)}>+ {$i18n.t('Add person')}</button>
													{#if pickFor === target.channel_id}
														<div class="absolute z-20 mt-1 max-h-60 w-64 overflow-y-auto rounded-xl border border-gray-100 bg-white p-1 shadow-lg dark:border-gray-800 dark:bg-gray-900">
															{#each view.members.filter((m) => !target.user_ids.includes(m.id)) as m (m.id)}
																<button type="button" class="flex w-full items-center justify-between gap-2 rounded-lg px-2 py-1.5 text-left text-xs hover:bg-gray-50 dark:hover:bg-gray-850" on:click={() => togglePerson(target.channel_id, m.id)}>
																	<span>{m.name}{m.is_admin ? ` · ${$i18n.t('admin')}` : ''}</span>
																	<span class="text-gray-500">{m.email}</span>
																</button>
															{:else}
																<span class="block px-2 py-1.5 text-xs text-gray-500">{$i18n.t('Everybody is picked')}</span>
															{/each}
														</div>
													{/if}
												</span>
											</div>
										{:else}
											<div class="flex flex-wrap items-center gap-1.5">
												{#each view.roles as role (role.key)}
													<button type="button" class="inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-xs {target.roles.includes(role.key) ? 'bg-gray-900 text-white dark:bg-gray-100 dark:text-gray-900' : 'border border-gray-200 dark:border-gray-700'}" on:click={() => toggleRole(target.channel_id, role.key)}>
														{role.name}
														<span class="text-[11px] opacity-70">{$i18n.t('{{count}} people', { count: role.ids.length })}</span>
													</button>
												{:else}
													<span class="text-xs text-gray-500">{$i18n.t('This channel has no roles yet (Members & roles of the channel).')}</span>
												{/each}
												{#if target.roles.length}<span class="text-xs text-gray-600">→ {$i18n.t('{{count}} people', { count: roleCount(view, target.roles) })}</span>{/if}
											</div>
											<span class="text-xs text-gray-500">{$i18n.t('Roles declared in the channel (Members & roles).')}</span>
										{/if}
									</div>
								{/each}

								<div class="flex flex-wrap items-center gap-2">
									<span class="relative">
										<button type="button" class="h-8 rounded-xl border border-dashed border-gray-300 px-3 text-xs dark:border-gray-600" disabled={!remaining} on:click={() => (adding = !adding)}>+ {$i18n.t('Add channel')}</button>
										{#if adding}
											<div class="absolute z-20 mt-1 w-72 rounded-xl border border-gray-100 bg-white p-2 shadow-lg dark:border-gray-800 dark:bg-gray-900">
												<input class="mb-1 w-full rounded-lg border border-gray-200 bg-transparent px-2 py-1 text-xs outline-none dark:border-gray-700" placeholder={$i18n.t('Search channels')} bind:value={channelFilter} />
												<div class="max-h-60 overflow-y-auto">
													{#each shownChannels as c (c.id)}
														<button type="button" class="flex w-full items-center justify-between rounded-lg px-2 py-1.5 text-left text-xs hover:bg-gray-50 dark:hover:bg-gray-850" on:click={() => addChannel(c.id)}>
															<span>#{c.name}</span><span class="text-gray-500">{$i18n.t('{{count}} members', { count: c.members })}</span>
														</button>
													{:else}
														<span class="block px-2 py-1.5 text-xs text-gray-500">{$i18n.t('No channel')}</span>
													{/each}
												</div>
											</div>
										{/if}
									</span>
									<button type="button" class="h-8 rounded-xl border border-gray-200 px-3 text-xs disabled:opacity-50 dark:border-gray-700" disabled={!remaining} on:click={addAllChannels}>
										{$i18n.t('Select all channels ({{count}})', { count: remaining })}
									</button>
									{#if form.config.targets.length > 1}
										<button type="button" class="h-8 rounded-xl px-3 text-xs text-red-600 hover:bg-red-50 dark:hover:bg-red-950/30" on:click={removeAllChannels}>{$i18n.t('Remove all channels')}</button>
									{/if}
								</div>

								{#if access.is_admin}
									<div class="flex flex-col gap-2 rounded-xl border border-gray-100 p-3 dark:border-gray-800">
										<span class="text-xs font-medium text-gray-600">{$i18n.t('Anybody')} <span class="font-normal text-gray-500">({$i18n.t('administrators only')})</span></span>
										<div class="flex flex-wrap gap-1.5">
											{#each form.config.people as id (id)}
												<span class="inline-flex items-center gap-1.5 rounded-full border border-gray-200 px-2.5 py-1 text-xs dark:border-gray-700">
													{peopleNames[id] ?? id}
													<button type="button" class="text-gray-400 hover:text-red-600" aria-label={$i18n.t('Remove')} on:click={() => removePerson(id)}>×</button>
												</span>
											{/each}
										</div>
										<div class="relative max-w-[420px]">
											<input class="h-9 w-full rounded-xl border border-gray-200 bg-transparent px-3 text-sm outline-none dark:border-gray-700" placeholder={$i18n.t('Search by name or email…')} bind:value={peopleQuery} on:input={searchPeople} />
											{#if peopleResults.length}
												<div class="absolute z-20 mt-1 w-full rounded-xl border border-gray-100 bg-white p-1 shadow-lg dark:border-gray-800 dark:bg-gray-900">
													{#each peopleResults as person (person.id)}
														<button type="button" class="flex w-full justify-between gap-2 rounded-lg px-2 py-1.5 text-left text-xs hover:bg-gray-50 dark:hover:bg-gray-850" on:click={() => addPerson(person)}>
															<span>{person.name}</span><span class="text-gray-500">{person.email}</span>
														</button>
													{/each}
												</div>
											{/if}
										</div>
										{#if groups.length}
											<span class="text-xs font-medium text-gray-600">{$i18n.t('By user group')}</span>
											<div class="flex flex-wrap gap-1.5">
												{#each groups as g (g.id)}
													<button type="button" class="rounded-full px-2.5 py-1 text-xs {form.config.groups.includes(g.id) ? 'bg-gray-900 text-white dark:bg-gray-100 dark:text-gray-900' : 'border border-gray-200 dark:border-gray-700'}" on:click={() => toggleGroup(g.id)}>
														{g.name}{g.members != null ? ` · ${g.members}` : ''}
													</button>
												{/each}
											</div>
										{/if}
									</div>
								{/if}

								{#if preview}
									<div class="rounded-xl bg-gray-50 px-3 py-2.5 text-[13px] leading-relaxed dark:bg-gray-850">
										{@html DOMPurify.sanitize(
											$i18n.t('In total <b>{{count}} recipients</b>.', { count: preview.total }) +
												(several.length
													? ' ' +
														$i18n.t('<b>{{name}}</b> is in {{n}} channels: gets <b>1 combined message</b> naming all of them.', {
															name: several[0].name,
															n: several[0].channels.length
														}) +
														(several.length > 1 ? ' ' + $i18n.t('({{count}} people like that)', { count: several.length }) : '')
													: '')
										)}
									</div>
								{:else if previewError}
									<div class="rounded-xl bg-amber-50 px-3 py-2 text-xs text-amber-800 dark:bg-amber-950/30 dark:text-amber-300">{previewError}</div>
								{/if}
								<label class="flex items-start gap-2 text-sm">
									<input type="checkbox" class="mt-1" bind:checked={form.config.include_admins} on:change={refresh} />
									<span class="flex flex-col">
										{$i18n.t('Include administrators in the channel')}
										<span class="text-xs text-gray-500">{$i18n.t('Administrators are not reminded by default, even with Whole channel or By role.')}</span>
									</span>
								</label>
								<label class="flex items-center gap-2 text-sm">
									<input type="checkbox" bind:checked={form.config.copy_me} on:change={refresh} />
									{$i18n.t('Send me a copy')}
								</label>
							</section>

							<!-- 2. what -->
							<section class="flex flex-col gap-3 border-b border-gray-100 px-5 py-4 dark:border-gray-800">
								<h2 class="text-sm font-semibold">2. {$i18n.t('What to remind')}</h2>
								<label class="flex flex-col gap-1.5 text-xs font-medium text-gray-600">
									{$i18n.t('Title')}
									<input class="h-9 rounded-xl border border-gray-200 bg-transparent px-3 text-sm text-gray-900 outline-none dark:border-gray-700 dark:text-gray-100" maxlength="200" bind:value={form.config.title} on:input={refresh} />
								</label>
								<label class="flex flex-col gap-1.5 text-xs font-medium text-gray-600">
									{$i18n.t('Message')}
									<textarea rows="4" class="rounded-xl border border-gray-200 bg-transparent px-3 py-2 text-sm leading-relaxed text-gray-900 outline-none dark:border-gray-700 dark:text-gray-100" maxlength="4000" bind:value={form.config.body} on:input={refresh}></textarea>
									<span class="font-normal text-gray-500">{$i18n.t('Sent exactly as written to every recipient, not rewritten by the AI. With several channels the title gets the recipient’s channel ("· #channel", or "· n channels" for someone in several), and the message starts with their channels.')}</span>
								</label>
								<label class="flex items-start gap-2 text-sm">
									<input type="checkbox" class="mt-1" bind:checked={form.config.with_due} on:change={refresh} />
									<span class="flex flex-col">
										{$i18n.t('Add each person’s work due soon')}
										<span class="text-xs text-gray-500">{$i18n.t('Each person also sees the items they are in charge of that are due soon or overdue in the chosen channels (from the progress tables).')}</span>
									</span>
								</label>
							</section>

							<!-- 3. when -->
							<section class="flex flex-col gap-3 border-b border-gray-100 px-5 py-4 dark:border-gray-800">
								<h2 class="text-sm font-semibold">3. {$i18n.t('When to remind')}</h2>
								<div role="radiogroup" aria-label={$i18n.t('Frequency')} class="inline-flex w-fit flex-wrap gap-0.5 rounded-lg bg-gray-100 p-0.5 text-sm dark:bg-gray-850">
									{#each FREQUENCIES as [value, label]}
										<button type="button" role="radio" aria-checked={form.config.timing.frequency === value} class="h-8 rounded-md px-3 {form.config.timing.frequency === value ? 'bg-white font-semibold shadow-sm dark:bg-gray-900' : 'text-gray-500'}" on:click={() => setFrequency(value)}>{$i18n.t(label)}</button>
									{/each}
								</div>
								{#if form.config.timing.frequency === 'once'}
									<label class="flex w-fit flex-col gap-1.5 text-xs font-medium text-gray-600">
										{$i18n.t('Date')}
										<input type="date" class="h-9 rounded-xl border border-gray-200 bg-transparent px-3 text-sm dark:border-gray-700" bind:value={form.config.timing.date} on:change={refresh} />
									</label>
								{:else if form.config.timing.frequency === 'weekly'}
									<div class="flex flex-col gap-1.5">
										<span class="text-xs font-medium text-gray-600">{$i18n.t('Days of the week')}</span>
										<div class="flex flex-wrap gap-1.5">
											{#each WEEKDAYS as day, i}
												<button type="button" aria-pressed={form.config.timing.weekdays.includes(i)} class="h-9 w-11 rounded-lg border text-sm {form.config.timing.weekdays.includes(i) ? 'border-gray-900 bg-gray-900 font-semibold text-white dark:border-gray-100 dark:bg-gray-100 dark:text-gray-900' : 'border-gray-200 dark:border-gray-700'}" on:click={() => toggleWeekday(i)}>{day}</button>
											{/each}
										</div>
									</div>
								{:else if form.config.timing.frequency === 'monthly'}
									<label class="flex w-fit flex-col gap-1.5 text-xs font-medium text-gray-600">
										{$i18n.t('Day of the month')}
										<select class="h-9 rounded-xl border border-gray-200 bg-transparent px-2 text-sm dark:border-gray-700" bind:value={form.config.timing.month_day} on:change={refresh}>
											{#each Array.from({ length: 28 }, (_, i) => i + 1) as d}<option value={d}>{d}</option>{/each}
											<option value={-1}>{$i18n.t('Last day of the month')}</option>
										</select>
									</label>
								{/if}
								<div class="flex flex-wrap items-end gap-4">
									<div class="flex flex-col gap-1.5">
										<span class="text-xs font-medium text-gray-600">{$i18n.t('Time')}</span>
										<div class="flex flex-wrap items-center gap-2">
											{#each form.config.timing.times as _, i}
												<span class="inline-flex items-center gap-1">
													<input type="time" class="h-9 rounded-xl border border-gray-200 bg-transparent px-2 text-sm dark:border-gray-700" bind:value={form.config.timing.times[i]} on:change={refresh} />
													{#if form.config.timing.times.length > 1}
														<button type="button" class="text-gray-400 hover:text-red-600" aria-label={$i18n.t('Remove')} on:click={() => removeTime(i)}>×</button>
													{/if}
												</span>
											{/each}
											{#if form.config.timing.times.length < MAX_TIMES}
												<button type="button" class="h-9 rounded-xl border border-dashed border-gray-300 px-3 text-xs dark:border-gray-600" on:click={addTime}>+ {$i18n.t('Add time')}</button>
											{/if}
										</div>
									</div>
									<span class="pb-2.5 text-xs text-gray-500">{$i18n.t('Vietnam time (GMT+7)')}</span>
								</div>
								<label class="flex items-center gap-2 text-sm">
									<input type="checkbox" bind:checked={form.config.timing.skip_holidays} on:change={refresh} />
									{$i18n.t('Skip public holidays')}
								</label>
								{#if preview}
									<div class="rounded-xl bg-gray-50 px-3 py-2.5 text-[13px] dark:bg-gray-850">
										{$i18n.t('Next reminder')}: <b>{fmt(preview.next_run_at)}</b>
										{#if form.id}
											{@const s = schedules.find((x) => x.id === form?.id)}
											{#if s?.last_run_at} · {$i18n.t('last time')}: {short(s.last_run_at)} – {$i18n.t('sent to {{count}} people', { count: s.last_result?.people ?? 0 })}{/if}
										{/if}
									</div>
								{/if}
							</section>

							<!-- 4. via -->
							<section class="flex flex-col gap-3 px-5 py-4">
								<h2 class="text-sm font-semibold">4. {$i18n.t('Send by')}</h2>
								<div class="grid grid-cols-[repeat(auto-fit,minmax(200px,1fr))] gap-2.5">
									<label class="flex flex-col gap-1.5 rounded-xl border border-gray-100 p-3 dark:border-gray-800">
										<span class="flex items-center justify-between text-sm font-semibold">{$i18n.t('NCS AI notification')} <input type="checkbox" bind:checked={form.config.via.notify} on:change={refresh} /></span>
										<span class="text-xs text-gray-500">{$i18n.t('The notification bell on the web')}</span>
									</label>
									<label class="flex flex-col gap-1.5 rounded-xl border border-gray-100 p-3 dark:border-gray-800 {access.email ? '' : 'opacity-50'}">
										<span class="flex items-center justify-between text-sm font-semibold">Email <input type="checkbox" disabled={!access.email} bind:checked={form.config.via.email} on:change={refresh} /></span>
										<span class="text-xs text-gray-500">{access.email ? $i18n.t('The login email of each person') : $i18n.t('Switched off by the administrator')}</span>
									</label>
									<label class="flex flex-col gap-1.5 rounded-xl border border-gray-100 p-3 dark:border-gray-800 {access.telegram && access.telegram_ready ? '' : 'opacity-60'}">
										<span class="flex items-center justify-between text-sm font-semibold">Telegram <input type="checkbox" disabled={!access.telegram || !access.telegram_ready} bind:checked={form.config.via.telegram} on:change={refresh} /></span>
										<span class="text-xs text-gray-500">
											{#if !access.telegram}
												{$i18n.t('Switched off by the administrator')}
											{:else if !access.telegram_ready}
												{$i18n.t('Needs your own bot and linked Telegram: you {{why}} (Settings → Account → Telegram).', { why: access.telegram_why })}
											{:else if preview}
												{$i18n.t('{{linked}}/{{total}} people linked', { linked: preview.telegram_linked, total: preview.total })}
											{:else}
												{$i18n.t('Through each person’s own bot')}
											{/if}
										</span>
									</label>
								</div>
								{#if form.config.via.telegram && preview && notLinked.length}
									<div class="rounded-xl bg-amber-50 px-3 py-2.5 text-xs text-amber-900 dark:bg-amber-950/30 dark:text-amber-300">
										{notLinked.length === 1
											? $i18n.t('{{name}} has not set an own bot and linked Telegram: gets it by notification and email only.', { name: notLinked[0].name })
											: $i18n.t('{{name}} and {{count}} others have not set an own bot and linked Telegram: they get it by notification and email only.', { name: notLinked[0].name, count: notLinked.length - 1 })}
										{$i18n.t('Someone who turned Telegram off in Settings → Notifications does not get it by Telegram either.')}
									</div>
								{/if}
							</section>

							<div class="flex flex-wrap items-center justify-between gap-2.5 border-t border-gray-100 px-5 py-4 dark:border-gray-800">
								{#if form.id}
									<button type="button" class="h-9 rounded-xl px-3 text-sm text-red-600 hover:bg-red-50 dark:hover:bg-red-950/30" on:click={() => (confirmDelete = true)}>{$i18n.t('Delete reminder')}</button>
								{:else}
									<span></span>
								{/if}
								<div class="flex flex-wrap gap-2.5">
									<button type="button" class="flex h-9 items-center gap-1.5 rounded-xl border border-gray-200 px-3.5 text-sm disabled:opacity-50 dark:border-gray-700" disabled={testing || saving} on:click={test}>
										{#if testing}<Spinner className="size-3" />{/if}{$i18n.t('Send a test to me')}
									</button>
									<button type="button" class="flex h-9 items-center gap-1.5 rounded-xl bg-black px-4 text-sm font-medium text-white disabled:opacity-50 dark:bg-white dark:text-black" disabled={saving} on:click={save}>
										{#if saving}<Spinner className="size-3" />{/if}{$i18n.t('Save reminder')}
									</button>
								</div>
							</div>
						</main>

						<!-- preview -->
						<aside class="flex min-w-0 max-w-[340px] flex-[1_1_280px] flex-col gap-2.5">
							<div class="text-xs font-semibold uppercase tracking-wide text-gray-500">{$i18n.t('Preview')}</div>
							<div role="tablist" class="inline-flex w-fit gap-0.5 rounded-lg bg-gray-100 p-0.5 text-xs dark:bg-gray-850">
								{#each [['telegram', 'Telegram'], ['email', 'Email'], ['notify', $i18n.t('Notification')]] as [key, label]}
									<button type="button" role="tab" aria-selected={previewTab === key} class="h-7 rounded-md px-3 {previewTab === key ? 'bg-white font-semibold shadow-sm dark:bg-gray-900' : 'text-gray-500'}" on:click={() => (previewTab = key)}>{label}</button>
								{/each}
							</div>
							{#if preview?.sample}
								{#if previewTab === 'telegram'}
									<div class="flex flex-col gap-2.5 rounded-2xl bg-[#17212b] p-4">
										<div class="flex items-center gap-2.5">
											<div aria-hidden="true" class="flex size-8 items-center justify-center rounded-full bg-[#e1577a] text-xs font-bold text-white">NK</div>
											<div class="flex flex-col"><span class="text-[13px] font-semibold text-white">{$i18n.t('Each person’s own bot')}</span><span class="text-[11px] text-[#9aa7b4]">bot</span></div>
										</div>
										<div class="whitespace-pre-wrap rounded-xl bg-[#232e3c] p-3 text-[13px] leading-relaxed text-[#e9eef3] [&_i]:text-[#9aa7b4]">
											{@html DOMPurify.sanitize(preview.sample.telegram)}
										</div>
									</div>
								{:else if previewTab === 'email'}
									<div class="rounded-2xl border border-gray-100 bg-white p-4 text-gray-900 dark:border-gray-800">
										<div class="mb-2 text-xs text-gray-500">{$i18n.t('Subject')}: {preview.sample.title}</div>
										{@html DOMPurify.sanitize(preview.sample.email)}
									</div>
								{:else}
									<div class="flex flex-col gap-1 rounded-2xl border border-gray-100 bg-white p-4 text-sm dark:border-gray-800 dark:bg-gray-900">
										<span class="font-semibold">{preview.sample.title}</span>
										<span class="line-clamp-4 text-gray-600 dark:text-gray-400">{form.config.body}</span>
									</div>
								{/if}
								<p class="text-xs text-gray-500">
									{preview.sample.channels.length > 1
										? $i18n.t('Preview for {{name}}: in {{count}} channels, so one combined message. Each person sees their own work.', { name: preview.sample.name, count: preview.sample.channels.length })
										: $i18n.t('Preview for {{name}}. Each person sees their own work.', { name: preview.sample.name })}
								</p>
							{:else}
								<p class="text-xs text-gray-500">{$i18n.t('Choose recipients and write the title and message to see the preview.')}</p>
							{/if}
						</aside>
					{:else}
						<div class="flex-1 self-center p-6 text-center text-sm text-gray-500">{$i18n.t('Choose a reminder or press New reminder.')}</div>
					{/if}
				</div>
			{:else if received}
				<!-- reminders I receive -->
				<div class="flex flex-col gap-1">
					<h1 class="text-xl font-semibold">{$i18n.t('Reminders I receive')}</h1>
					<p class="text-sm text-gray-500">{$i18n.t('Reminders that channel owners or managers set for you, and the system’s due date reminders.')}</p>
				</div>
				<div class="flex flex-wrap items-start gap-5">
					<main class="flex min-w-0 flex-[999_1_560px] flex-col gap-3">
						{#each received.schedules as s (s.id)}
							<article class="flex flex-col gap-2 rounded-2xl border border-gray-100 bg-white p-4 dark:border-gray-800 dark:bg-gray-900">
								<div class="flex flex-wrap items-center justify-between gap-2">
									<h2 class="text-[15px] font-semibold">{s.title}</h2>
									<span class="text-xs text-gray-600 dark:text-gray-400">{$i18n.t('Next')}: {short(s.next_run_at)}</span>
								</div>
								<div class="text-[13px] text-gray-700 dark:text-gray-300">
									{$i18n.t('From')} <b>{s.owner.name}</b>{s.channel_names.length ? ` · ${s.channel_names.map((n) => `#${n}`).join(', ')}` : ''} · {s.when}{s.whole_channel ? ` · ${$i18n.t('whole channel')}` : ''}
								</div>
								<div class="whitespace-pre-wrap rounded-xl bg-gray-50 px-3 py-2.5 text-[13px] leading-relaxed text-gray-600 dark:bg-gray-850 dark:text-gray-400">{s.body}</div>
								<div class="flex flex-wrap gap-1.5">
									{#each (['notify', 'email', 'telegram'] as const).filter((k) => s.via?.[k]) as k}
										<span class="rounded-full bg-gray-100 px-2 py-0.5 text-xs dark:bg-gray-800">{wayLabel(k)}</span>
									{/each}
									{#if s.with_due}<span class="rounded-full bg-blue-50 px-2 py-0.5 text-xs text-blue-700 dark:bg-blue-950/40 dark:text-blue-300">{$i18n.t('With your work due soon')}</span>{/if}
								</div>
							</article>
						{:else}
							<p class="text-sm text-gray-500">{$i18n.t('Nobody reminds you on a schedule yet.')}</p>
						{/each}
						<article class="flex flex-col gap-2 rounded-2xl border border-dashed border-gray-200 bg-white p-4 dark:border-gray-700 dark:bg-gray-900">
							<div class="flex flex-wrap items-center justify-between gap-2">
								<h2 class="text-[15px] font-semibold">{$i18n.t('Due date reminders')}</h2>
								<span class="text-xs text-gray-600 dark:text-gray-400">{$i18n.t('Every day')}</span>
							</div>
							<div class="text-[13px] text-gray-700 dark:text-gray-300">{$i18n.t('From the system · the items you are in charge of that are due today, tomorrow and overdue, in every channel')}</div>
						</article>
					</main>
					<aside class="flex min-w-0 max-w-[380px] flex-[1_1_300px] flex-col gap-3">
						<section class="flex flex-col gap-3 rounded-2xl border border-gray-100 bg-white p-4 dark:border-gray-800 dark:bg-gray-900">
							<h2 class="text-sm font-semibold">{$i18n.t('You receive reminders by')}</h2>
							<label class="flex items-center justify-between gap-2.5 text-[13px]">
								<span class="flex flex-col">Email<span class="text-xs text-gray-500">{received.prefs.email_address}</span></span>
								<Switch bind:state={received.prefs.email} ariaLabel="Email" on:change={() => savePref('trackerEmailReminders', !!received?.prefs.email)} />
							</label>
							<label class="flex items-center justify-between gap-2.5 text-[13px]">
								<span class="flex flex-col">
									Telegram
									<span class="text-xs {received.prefs.telegram_ready ? 'text-green-700' : 'text-amber-700'}">
										{received.prefs.telegram_ready ? $i18n.t('Own bot linked') : $i18n.t('You {{why}} (Settings → Account → Telegram)', { why: received.prefs.telegram_why })}
									</span>
								</span>
								<Switch bind:state={received.prefs.telegram} ariaLabel="Telegram" on:change={() => savePref('trackerTelegramReminders', !!received?.prefs.telegram)} />
							</label>
							<p class="text-xs text-gray-500">{$i18n.t('Web notifications are always on. Turning Email or Telegram off applies to every reminder you receive; also in Settings → Notifications.')}</p>
						</section>
						<section class="flex flex-col gap-2.5 rounded-2xl border border-gray-100 bg-white p-4 dark:border-gray-800 dark:bg-gray-900">
							<h2 class="text-sm font-semibold">{$i18n.t('Received lately')}</h2>
							{#each received.recent as r (r.id)}
								<div class="flex justify-between gap-2 text-[13px]"><span>{r.test ? '[Gửi thử] ' : ''}{r.title}</span><span class="whitespace-nowrap text-gray-500">{short(r.sent_at)}</span></div>
							{:else}
								<span class="text-xs text-gray-500">{$i18n.t('Nothing yet.')}</span>
							{/each}
						</section>
					</aside>
				</div>
			{/if}
		</div>
	</div>
</div>

<ConfirmDialog
	bind:show={confirmDelete}
	title={$i18n.t('Delete reminder')}
	message={$i18n.t('Delete this reminder? Nobody receives it any more.')}
	on:confirm={remove}
/>
