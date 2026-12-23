<script lang="ts">
	// One piece of work: on the left how its status, progress and deadline changed (the tracker), on the right the time
	// people recorded on it (the timesheet). The two are joined by its code and neither changes the other.
	import { getContext } from 'svelte';

	import {
		getWorkHistory,
		type TimeEntry,
		type WorkChange,
		type WorkHistory
	} from '$lib/apis/tracker';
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

	const day = (value: string | null | undefined, today: string) =>
		value
			? shortDay(value) + (value.slice(0, 4) === today.slice(0, 4) ? '' : `/${value.slice(0, 4)}`)
			: '';

	// "Đang thực hiện, 50%", "Hạn 12/12 → 15/12", as short sentences.
	const said = (line: WorkChange, today: string): string[] => {
		const { truoc, sau } = line;
		const moved = (before: string, after: string) => (before ? `${before} → ${after}` : after);
		const out: string[] = [];
		if (line.loai === 'tao') out.push($i18n.t('Work created'));
		if (line.noi_dung) out.push(line.noi_dung);
		if (sau.ten && line.loai !== 'tao') out.push(`${moved(truoc.ten ?? '', sau.ten)}`);
		if (sau.trang_thai)
			out.push(
				moved(
					truoc.trang_thai ? $i18n.t(STATUS[truoc.trang_thai].label) : '',
					$i18n.t(STATUS[sau.trang_thai].label)
				)
			);
		if (sau.tien_do !== null && sau.tien_do !== undefined)
			out.push(
				`${$i18n.t('Progress')} ${moved(truoc.tien_do !== null && truoc.tien_do !== undefined ? `${truoc.tien_do}%` : '', `${sau.tien_do}%`)}`
			);
		if (sau.vuong_mac) out.push(`${$i18n.t('Blocker')}: ${sau.vuong_mac}`);
		else if ('vuong_mac' in sau && truoc.vuong_mac) out.push($i18n.t('unblocked'));
		if (sau.han)
			out.push(`${$i18n.t('Due date')} ${moved(day(truoc.han, today), day(sau.han, today))}`);
		else if ('han' in sau && truoc.han) out.push($i18n.t('No due date set'));
		if (sau.phu_trach?.length)
			out.push(
				`${$i18n.t('Assignee')}: ${moved((truoc.phu_trach ?? []).join(', '), sau.phu_trach.join(', '))}`
			);
		else if ('phu_trach' in sau && truoc.phu_trach?.length) out.push($i18n.t('Unassigned'));
		return out;
	};

	$: lines = work
		? work.timeline
				.map((line) => ({ line, text: said(line, work?.today ?? '') }))
				.filter((l) => l.text.length)
		: [];
	$: status = work ? STATUS[work.item.trang_thai] : null;
	$: mayChange = (entry: TimeEntry) => work?.can_manage || entry.user_id === work?.user_id;

	const saved = () => {
		load(channelId, itemId);
		onChanged();
	};
</script>

<svelte:window on:keydown={(e) => e.key === 'Escape' && !logging && !paused && onClose()} />

<div
	class="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4"
	role="presentation"
	on:click|self={onClose}
>
	<div
		class="flex max-h-[90vh] w-full max-w-3xl flex-col gap-4 overflow-y-auto rounded-2xl bg-white p-5 text-sm shadow-xl dark:bg-gray-900"
		role="dialog"
		aria-modal="true"
		aria-label={work?.item.ten ?? $i18n.t('Work item')}
	>
		{#if failed && !work}
			<div class="flex items-center justify-between gap-3">
				<span class="text-red-600 dark:text-red-400">{failed}</span>
				<button type="button" class="text-xs text-gray-500" on:click={onClose}
					>{$i18n.t('Close')}</button
				>
			</div>
		{:else if !work}
			<div class="flex justify-center py-10"><Spinner className="size-5" /></div>
		{:else}
			<div>
				<div class="flex items-start justify-between gap-3">
					<h2 class="min-w-0 break-words text-base font-semibold text-gray-900 dark:text-gray-100">
						{#if work.code}<span class="font-mono text-sm font-medium text-gray-500"
								>{work.code.ma}</span
							>{/if}
						{work.item.ten}
					</h2>
					<button
						type="button"
						class="shrink-0 rounded-lg px-1.5 text-lg leading-6 text-gray-500 hover:bg-gray-100 hover:text-gray-900 dark:hover:bg-gray-800 dark:hover:text-white"
						aria-label={$i18n.t('Close')}
						on:click={onClose}>×</button
					>
				</div>
				<p class="mt-0.5 text-xs text-gray-500 dark:text-gray-400">
					{$i18n.t(
						'The same work: its progress and the time spent, joined by its code. Recording time does not change the progress.'
					)}
				</p>
				<div class="mt-3 flex flex-wrap gap-2 empty:hidden">
					{#if onEdit}
						<button
							type="button"
							class="rounded-lg border border-gray-200 px-3 py-1.5 text-xs text-gray-900 hover:bg-gray-50 dark:border-gray-700 dark:text-gray-100 dark:hover:bg-gray-800"
							on:click={onEdit}>{$i18n.t('Update status')}</button
						>
					{/if}
					{#if work.can_log}
						<button
							type="button"
							class="rounded-lg bg-gray-900 px-3 py-1.5 text-xs text-white dark:bg-white dark:text-gray-900"
							on:click={() => (logging = { day: work?.today ?? '' })}>{$i18n.t('Log time')}</button
						>
					{/if}
				</div>
			</div>

			<div class="grid gap-6 md:grid-cols-2">
				<section class="min-w-0">
					<div
						class="flex items-center justify-between gap-2 border-b border-gray-200 pb-2 dark:border-gray-700"
					>
						<h3 class="font-medium text-gray-900 dark:text-gray-100">
							{$i18n.t('Tracker: how it is going')}
						</h3>
						{#if status}
							<span class="shrink-0 rounded-full px-2 py-0.5 text-[0.6875rem] {status.pill}"
								>{$i18n.t(status.label)}</span
							>
						{/if}
					</div>
					<ul class="divide-y divide-gray-100 text-xs dark:divide-gray-800">
						{#each lines as { line, text }}
							<li class="grid grid-cols-[3.25rem_1fr] gap-2 py-2">
								<span class="tabular-nums text-gray-500">{day(line.ngay, work.today)}</span>
								<div class="min-w-0 break-words text-gray-800 dark:text-gray-200">
									{text.join(' · ')}
									{#if line.nguoi}
										<div class="text-[0.6875rem] text-gray-500">
											{line.qua === 'chat'
												? $i18n.t('AI assistant, asked by {{name}}', { name: line.nguoi })
												: line.nguoi}
										</div>
									{:else if line.loai === 'ghi_nhan'}
										<div class="text-[0.6875rem] text-gray-500">
											{$i18n.t('Current value; the change itself was not recorded.')}
										</div>
									{/if}
								</div>
							</li>
						{/each}
					</ul>
				</section>

				<section class="min-w-0">
					<div
						class="flex items-center justify-between gap-2 border-b border-gray-200 pb-2 dark:border-gray-700"
					>
						<h3 class="font-medium text-gray-900 dark:text-gray-100">
							{$i18n.t('Timesheet: time spent')}
						</h3>
						<span
							class="shrink-0 rounded-full bg-blue-50 px-2 py-0.5 text-[0.6875rem] tabular-nums text-blue-700 dark:bg-blue-950 dark:text-blue-300"
							>{duration(work.code?.phut ?? 0)}</span
						>
					</div>
					{#if work.entries.length}
						<ul class="divide-y divide-gray-100 text-xs dark:divide-gray-800">
							{#each work.entries as entry (entry.id)}
								<li class="grid grid-cols-[3.25rem_1fr_auto] items-start gap-2 py-2">
									<span class="tabular-nums text-gray-500">{day(entry.ngay, work.today)}</span>
									<div class="min-w-0 break-words text-gray-800 dark:text-gray-200">
										<span class="font-semibold tabular-nums">{duration(entry.phut)}</span>, {work
											.names[entry.user_id] ?? $i18n.t('Former member')}
										{#if entry.ghi_chu}
											<div class="text-gray-500 dark:text-gray-400">{entry.ghi_chu}</div>
										{/if}
									</div>
									{#if mayChange(entry)}
										<button
											type="button"
											class="rounded-lg border border-gray-200 px-2 py-1 text-gray-700 hover:bg-gray-50 dark:border-gray-700 dark:text-gray-200 dark:hover:bg-gray-800"
											on:click={() => (logging = { day: entry.ngay, entry })}
											>{$i18n.t('Edit')}</button
										>
									{/if}
								</li>
							{/each}
						</ul>
					{:else}
						<div class="py-3 text-xs text-gray-500">{$i18n.t('No time recorded yet.')}</div>
					{/if}
					{#if !work.sees_all && work.code?.phut}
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
