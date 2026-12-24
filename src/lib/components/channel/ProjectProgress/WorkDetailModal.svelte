<script lang="ts">
	// One piece of work. On top, what it is now, each value leading to where it was said; below, its story: the
	// messages, files and changes by hand it comes from, next to the time people recorded on it.
	import { getContext, tick } from 'svelte';

	import {
		getWorkHistory,
		type TimeEntry,
		type WorkField,
		type WorkHistory,
		type WorkStep
	} from '$lib/apis/tracker';
	import FileItem from '$lib/components/common/FileItem.svelte';
	import Spinner from '$lib/components/common/Spinner.svelte';
	import LogTimeModal from './LogTimeModal.svelte';
	import { STATUS } from './status';
	import { duration, shortDay } from './timesheet';

	const i18n = getContext<any>('i18n');

	export let channelId: string;
	export let itemId: string;
	// Change its status, progress…: null when this person may not.
	export let onEdit: (() => void) | null = null;
	export let onChanged: () => void = () => {};
	export let onClose: () => void = () => {};
	export let version = 0;
	// Another window is open over this one: Escape is for that one.
	export let paused = false;

	let work: WorkHistory | null = null;
	let failed = '';
	let logging: { day: string; entry?: TimeEntry } | null = null;
	let dialog: HTMLElement | null = null;

	let asked = 0;
	const load = async (channel: string, item: string) => {
		const mine = ++asked;
		failed = '';
		try {
			const data = await getWorkHistory(localStorage.token, channel, item);
			if (mine === asked) work = data;
		} catch (error: any) {
			if (mine === asked) failed = `${error?.detail ?? error}`;
		}
	};
	$: (version, load(channelId, itemId));

	const dayOf = (value: string | null | undefined, today: string) =>
		value
			? shortDay(value) + (value.slice(0, 4) === today.slice(0, 4) ? '' : `/${value.slice(0, 4)}`)
			: '';
	const list = (value: any): string[] => (Array.isArray(value) ? value : value ? [value] : []);

	const LABELS: Record<WorkField, string> = {
		ten: 'Name',
		trang_thai: 'Status',
		tien_do: 'Progress',
		bat_dau: 'Start date',
		han: 'Due date',
		vuong_mac: 'Blocker',
		phu_trach: 'Assignee'
	};
	const shown = (field: WorkField, value: any, today: string): string => {
		if (value === null || value === undefined || value === '' || list(value).length === 0)
			return '—';
		if (field === 'trang_thai') return $i18n.t(STATUS[value]?.label ?? value);
		if (field === 'tien_do') return `${value}%`;
		if (field === 'bat_dau' || field === 'han') return dayOf(value, today);
		return list(value).join(', ');
	};

	// A long story shows how it began and its last steps; the rest on request.
	const LAST = 8;
	let whole = false;
	$: steps = (work?.buoc ?? []).filter(
		(s) => s.loai === 'tin' || s.tao || s.thay_doi.length || s.noi_dung
	);
	$: hidden = whole || steps.length <= LAST + 2 ? 0 : steps.length - LAST - 1;
	$: visible = hidden ? [steps[0], ...steps.slice(-LAST)] : steps;

	let open: Record<string, boolean> = {}; // long messages shown whole
	const isLong = (text: string) => text.length > 220 || text.split('\n').length > 4;

	let lit = '';
	let litTimer: ReturnType<typeof setTimeout>;
	const showStep = async (id: string) => {
		if (!visible.some((s) => s.id === id)) whole = true;
		await tick();
		document
			.getElementById(`work-step-${id}`)
			?.scrollIntoView({ block: 'center', behavior: 'smooth' });
		lit = id;
		clearTimeout(litTimer);
		litTimer = setTimeout(() => (lit = ''), 2000);
	};
	// "Lê Minh, 04/12": where a value of now was said.
	const origin = (field: WorkField, data: WorkHistory): { id: string; text: string } | null => {
		const step = data.buoc.find((s) => s.id === data.gia_tri[field]?.buoc);
		return step
			? {
					id: step.id,
					text: [step.nguoi, dayOf(step.ngay, data.today)].filter(Boolean).join(', ')
				}
			: null;
	};
	const messageLink = (step: WorkStep) =>
		`/channels/${channelId}?thread=${step.tra_loi || step.tin}${step.tra_loi ? `&message=${step.tin}` : ''}`;

	$: status = work ? STATUS[work.item.trang_thai] : null;
	$: facts = ['phu_trach', 'bat_dau', 'han', 'tien_do'] as WorkField[];
	$: mayChange = (entry: TimeEntry) => work?.can_manage || entry.user_id === work?.user_id;

	const saved = () => {
		load(channelId, itemId);
		onChanged();
	};
	const onKey = (event: KeyboardEvent) => {
		if (event.key !== 'Escape' || logging || paused) return;
		const dialogs = document.querySelectorAll('[aria-modal="true"]');
		if (dialogs[dialogs.length - 1] === dialog) onClose(); // else a file is open over it
	};

	const link =
		'text-gray-500 hover:text-blue-600 hover:underline dark:text-gray-400 dark:hover:text-blue-400';
	const chip =
		'inline-flex max-w-full items-center gap-1 rounded-md bg-gray-100 px-1.5 py-0.5 text-[0.6875rem] text-gray-700 dark:bg-gray-800 dark:text-gray-200';
</script>

<svelte:window on:keydown={onKey} />

<div
	class="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-3 sm:p-6"
	role="presentation"
	on:click|self={onClose}
>
	<div
		bind:this={dialog}
		class="flex max-h-full w-full max-w-4xl flex-col overflow-hidden rounded-2xl bg-white text-sm shadow-xl dark:bg-gray-900"
		role="dialog"
		aria-modal="true"
		aria-label={work?.item.ten ?? $i18n.t('Work item')}
	>
		{#if failed && !work}
			<div class="flex items-center justify-between gap-3 p-5">
				<span class="text-red-600 dark:text-red-400">{failed}</span>
				<button type="button" class="text-xs text-gray-500" on:click={onClose}
					>{$i18n.t('Close')}</button
				>
			</div>
		{:else if !work}
			<div class="flex justify-center py-16"><Spinner className="size-5" /></div>
		{:else}
			{@const data = work}
			<header class="shrink-0 border-b border-gray-100 px-5 pb-4 pt-4 dark:border-gray-800">
				<div class="flex items-start justify-between gap-3">
					<div class="min-w-0">
						<div class="flex flex-wrap items-center gap-2">
							{#if data.code}
								<span class="font-mono text-xs text-gray-500 dark:text-gray-400"
									>{data.code.ma}</span
								>
							{/if}
							{#if status}
								<span class="rounded-full px-2 py-0.5 text-[0.6875rem] font-medium {status.pill}"
									>{$i18n.t(status.label)}</span
								>
							{/if}
						</div>
						<h2
							class="mt-1 break-words text-lg font-semibold leading-snug text-gray-900 dark:text-gray-100"
						>
							{data.item.ten}
						</h2>
					</div>
					<button
						type="button"
						class="-mr-1.5 shrink-0 rounded-lg px-2 text-xl leading-7 text-gray-500 hover:bg-gray-100 hover:text-gray-900 dark:hover:bg-gray-800 dark:hover:text-white"
						aria-label={$i18n.t('Close')}
						on:click={onClose}>×</button
					>
				</div>

				<dl class="mt-3 flex flex-wrap gap-x-8 gap-y-3">
					{#each facts as field (field)}
						{@const from = origin(field, data)}
						<div class="min-w-24 max-w-64">
							<dt class="text-[0.6875rem] text-gray-500 dark:text-gray-400">
								{$i18n.t(LABELS[field])}
							</dt>
							<dd class="font-medium text-gray-900 dark:text-gray-100">
								{#if field === 'tien_do' && data.item.tien_do !== null}
									<span class="flex items-center gap-2 tabular-nums"
										>{data.item.tien_do}%<span
											class="h-1.5 w-16 overflow-hidden rounded-full bg-gray-100 dark:bg-gray-800"
											><span
												class="block h-full rounded-full {status?.color}"
												style="width: {data.item.tien_do}%"
											></span></span
										></span
									>
								{:else}
									{shown(field, data.item[field], data.today)}
								{/if}
							</dd>
							{#if from}
								<button
									type="button"
									class="block max-w-full truncate text-left text-[0.6875rem] {link}"
									title={$i18n.t('Show where this comes from')}
									on:click={() => showStep(from.id)}
									>{$i18n.t('From {{source}}', { source: from.text })}</button
								>
							{/if}
						</div>
					{/each}
				</dl>
				{#if data.item.vuong_mac}
					{@const from = origin('vuong_mac', data)}
					<div
						class="mt-3 rounded-lg bg-red-50 px-3 py-2 text-xs text-red-700 dark:bg-red-950/50 dark:text-red-300"
					>
						<span class="font-medium">{$i18n.t('Blocker')}:</span>
						{data.item.vuong_mac}
						{#if from}
							<button
								type="button"
								class="ml-1 opacity-80 hover:underline"
								title={$i18n.t('Show where this comes from')}
								on:click={() => showStep(from.id)}>({from.text})</button
							>
						{/if}
					</div>
				{/if}
				{#if onEdit || data.can_log}
					<div class="mt-3 flex flex-wrap gap-2">
						{#if data.can_log}
							<button
								type="button"
								class="rounded-lg bg-gray-900 px-3 py-1.5 text-xs text-white hover:bg-gray-700 dark:bg-white dark:text-gray-900 dark:hover:bg-gray-200"
								on:click={() => (logging = { day: data.today })}>{$i18n.t('Log time')}</button
							>
						{/if}
						{#if onEdit}
							<button
								type="button"
								class="rounded-lg border border-gray-200 px-3 py-1.5 text-xs text-gray-900 hover:bg-gray-50 dark:border-gray-700 dark:text-gray-100 dark:hover:bg-gray-800"
								on:click={onEdit}>{$i18n.t('Update status')}</button
							>
						{/if}
					</div>
				{/if}
			</header>

			<div
				class="grid min-h-0 flex-1 gap-x-8 gap-y-6 overflow-y-auto px-5 py-4 md:grid-cols-[minmax(0,1.5fr)_minmax(0,1fr)]"
			>
				<section class="min-w-0">
					<h3 class="mb-3 font-medium text-gray-900 dark:text-gray-100">
						{$i18n.t('Progress and sources')}
					</h3>
					{#if !steps.length}
						<div class="text-xs text-gray-500">{$i18n.t('No source recorded for this work.')}</div>
					{/if}
					<ol>
						{#each visible as step, index (step.id)}
							<li id="work-step-{step.id}" class="relative pb-4 pl-6 last:pb-0">
								{#if index < visible.length - 1}
									<span
										class="absolute bottom-[-0.375rem] left-[0.28rem] top-3 w-px bg-gray-200 dark:bg-gray-700"
										aria-hidden="true"
									></span>
								{/if}
								<span
									class="absolute left-0 top-[0.3125rem] size-2.5 rounded-full {step.tao
										? 'bg-blue-500'
										: step.thay_doi.length
											? 'bg-gray-900 dark:bg-gray-100'
											: 'border-2 border-gray-300 bg-white dark:border-gray-600 dark:bg-gray-900'}"
									aria-hidden="true"
								></span>
								<div
									class="-mx-2 rounded-lg px-2 pb-1 transition-colors duration-500 {lit === step.id
										? 'bg-blue-50 dark:bg-blue-950/60'
										: ''}"
								>
									<div class="flex flex-wrap items-baseline gap-x-2 text-xs">
										{#if step.nguoi}
											<span class="font-medium text-gray-900 dark:text-gray-100">{step.nguoi}</span>
										{/if}
										<span class="tabular-nums text-gray-500 dark:text-gray-400"
											>{dayOf(step.ngay, data.today)}{step.gio ? ` ${step.gio}` : ''}</span
										>
										{#if step.loai === 'sua'}
											<span class="text-gray-500 dark:text-gray-400"
												>{step.qua === 'chat'
													? $i18n.t('through the AI assistant')
													: step.qua === 'tracker'
														? $i18n.t('automatic')
														: $i18n.t('edited by hand')}</span
											>
										{:else if step.loai === 'khac'}
											<span class="text-gray-500 dark:text-gray-400"
												>{$i18n.t('source not recorded')}</span
											>
										{/if}
										{#if step.tin}
											<a href={messageLink(step)} class="ml-auto {link}" on:click={onClose}
												>{$i18n.t('Open message')}</a
											>
										{/if}
									</div>

									{#if step.tao || step.trung || step.thay_doi.length}
										<div class="mt-1 flex flex-wrap gap-1">
											{#if step.tao}
												<span
													class="rounded-md bg-blue-50 px-1.5 py-0.5 text-[0.6875rem] font-medium text-blue-700 dark:bg-blue-950 dark:text-blue-300"
													>{$i18n.t('Work created')}</span
												>
											{:else if step.trung}
												<span class="{chip} text-gray-600 dark:text-gray-300"
													>{$i18n.t('Same work added again, merged')}</span
												>
											{/if}
											{#each step.thay_doi as change}
												<span class={chip}>
													<span class="shrink-0 text-gray-500 dark:text-gray-400"
														>{$i18n.t(LABELS[change.truong])}</span
													>
													<span class="min-w-0 break-words font-medium"
														>{#if list(change.truoc).length || typeof change.truoc === 'number'}<span
																class="font-normal text-gray-500 dark:text-gray-400"
																>{shown(change.truong, change.truoc, data.today)} →{' '}</span
															>{/if}{shown(change.truong, change.sau, data.today)}</span
													>
												</span>
											{/each}
										</div>
									{/if}

									{#if step.noi_dung}
										<div
											class="mt-1.5 whitespace-pre-line break-words text-[0.8125rem] leading-relaxed text-gray-700 dark:text-gray-300 {isLong(
												step.noi_dung
											) && !open[step.id]
												? 'line-clamp-3'
												: ''}"
										>
											{step.noi_dung}{step.con_nua ? '…' : ''}
										</div>
										{#if isLong(step.noi_dung)}
											<button
												type="button"
												class="text-[0.6875rem] {link}"
												on:click={() => (open = { ...open, [step.id]: !open[step.id] })}
												>{open[step.id] ? $i18n.t('Show less') : $i18n.t('Show more')}</button
											>
										{/if}
									{/if}

									{#each step.tep as file (file.id)}
										<div class="mt-1.5">
											<FileItem
												className="w-fit max-w-full"
												colorClassName="bg-gray-50 border border-gray-200 hover:bg-gray-100 dark:bg-gray-850 dark:border-gray-700 dark:hover:bg-gray-800"
												item={{ id: file.id, url: file.id, name: file.ten, type: 'file' }}
												url={file.id}
												name={file.ten}
												type="file"
												size={0}
												small={true}
											/>
											{#each file.dong as row}
												<div class="mt-0.5 pl-1 text-[0.6875rem] text-gray-500 dark:text-gray-400">
													{$i18n.t('Table “{{table}}”, entry {{entry}}', {
														table: row.bang,
														entry: row.muc
													})}
												</div>
											{/each}
										</div>
									{/each}
								</div>
							</li>
							{#if hidden && index === 0}
								<li class="relative pb-4 pl-6">
									<span
										class="absolute bottom-[-0.375rem] left-[0.28rem] top-0 w-px bg-gray-200 dark:bg-gray-700"
										aria-hidden="true"
									></span>
									<button
										type="button"
										class="text-xs text-blue-600 hover:underline dark:text-blue-400"
										on:click={() => (whole = true)}
										>{$i18n.t('Show {{count}} more steps', { count: hidden })}</button
									>
								</li>
							{/if}
						{/each}
					</ol>
				</section>

				<section class="min-w-0">
					<div class="mb-2 flex items-baseline justify-between gap-2">
						<h3 class="font-medium text-gray-900 dark:text-gray-100">{$i18n.t('Time spent')}</h3>
						<span class="font-semibold tabular-nums text-gray-900 dark:text-gray-100"
							>{duration(data.code?.phut ?? 0)}</span
						>
					</div>
					{#if data.lam_tu}
						<div class="mb-1 flex items-baseline justify-between gap-2 text-xs">
							<span class="text-gray-500 dark:text-gray-400">{$i18n.t('Actually started')}</span>
							<span
								class="tabular-nums text-gray-900 dark:text-gray-100"
								title={$i18n.t('The first day time was recorded on this work')}
								>{dayOf(data.lam_tu, data.today)}</span
							>
						</div>
					{/if}
					{#if data.entries.length}
						<ul class="divide-y divide-gray-100 text-xs dark:divide-gray-800">
							{#each data.entries as entry (entry.id)}
								<li class="grid grid-cols-[2.75rem_minmax(0,1fr)_auto] items-baseline gap-2 py-2">
									<span class="tabular-nums text-gray-500 dark:text-gray-400"
										>{dayOf(entry.ngay, data.today)}</span
									>
									<div class="min-w-0 break-words text-gray-900 dark:text-gray-100">
										{data.names[entry.user_id] ?? $i18n.t('Former member')}
										{#if entry.ghi_chu}
											<div class="text-gray-500 dark:text-gray-400">{entry.ghi_chu}</div>
										{/if}
										{#if entry.tep}
											<div class="truncate text-[0.6875rem] text-gray-500" title={entry.tep}>
												{$i18n.t('From {{file}}', { file: entry.tep })}
											</div>
										{/if}
										{#if mayChange(entry)}
											<button
												type="button"
												class="text-[0.6875rem] {link}"
												on:click={() => (logging = { day: entry.ngay, entry })}
												>{$i18n.t('Edit')}</button
											>
										{/if}
									</div>
									<span class="font-medium tabular-nums text-gray-900 dark:text-gray-100"
										>{duration(entry.phut)}</span
									>
								</li>
							{/each}
						</ul>
					{:else}
						<div class="text-xs text-gray-500">{$i18n.t('No time recorded yet.')}</div>
					{/if}
					{#if !data.sees_all && data.code?.phut}
						<div
							class="border-t border-gray-100 pt-2 text-[0.6875rem] text-gray-500 dark:border-gray-800"
						>
							{$i18n.t("You see your own entries; the total is everyone's.")}
						</div>
					{/if}
				</section>
			</div>
		{/if}
	</div>
</div>

{#if logging && work?.code}
	<LogTimeModal
		choices={[work.code]}
		codeId={work.code.id}
		day={logging.day}
		entryId={logging.entry?.id ?? ''}
		workerId={logging.entry?.user_id ?? ''}
		onClose={() => (logging = null)}
		onSaved={saved}
	/>
{/if}
