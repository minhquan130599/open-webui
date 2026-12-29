<script lang="ts">
	// A week of recorded time, one line per piece of work. With channelId: the project's (its managers see everyone, a
	// member their own time); without: the viewer's own time in every project ("My work").
	import { getContext } from 'svelte';
	import { toast } from 'svelte-sonner';

	import {
		bindWorkCode,
		getMyTimesheet,
		getTimesheet,
		setProjectCode,
		type Timesheet,
		type WorkCode
	} from '$lib/apis/tracker';
	import Spinner from '$lib/components/common/Spinner.svelte';
	import LogTimeModal from './LogTimeModal.svelte';
	import WeekHours from './WeekHours.svelte';
	import WorkDetailModal from './WorkDetailModal.svelte';
	import { addDays, canLog, duration, mondayOf, shortDay, weekOf } from './timesheet';

	const i18n = getContext<any>('i18n');

	export let channelId: string | null = null;
	export let onChanged: () => void = () => {};
	export let onOpenWork: ((itemId: string) => void) | null = null;
	// Another number: read again (something was changed elsewhere).
	export let version = 0;

	let sheet: Timesheet | null = null;
	let failed = '';
	// The week shown first (its Monday); '': the current week, as the server counts it.
	export let monday = '';
	let person = ''; // '': everyone
	let logging: { codeId: string; day: string } | null = null;
	let busy = false;
	let targets: Record<string, string> = {}; // code still looking for its work -> the item chosen
	let projectCode = '';

	let asked = 0;
	const load = async (channel: string | null, week: string) => {
		const mine = ++asked;
		failed = '';
		try {
			const [start, end] = week ? [week, addDays(week, 6)] : [undefined, undefined];
			const data = channel
				? await getTimesheet(localStorage.token, channel, start, end)
				: await getMyTimesheet(localStorage.token, start, end);
			if (mine !== asked) return;
			if (sheet?.channel_id !== data.channel_id) person = '';
			if (sheet?.channel_id !== data.channel_id || !projectCode)
				projectCode = data.project_code ?? '';
			sheet = data;
		} catch (error: any) {
			if (mine === asked) failed = `${error?.detail ?? error}`;
		}
	};
	$: (version, load(channelId, monday));
	const reload = () => {
		load(channelId, monday);
		onChanged();
	};

	const WEEKDAYS = ['T2', 'T3', 'T4', 'T5', 'T6', 'T7', 'CN'];
	$: days = sheet ? weekOf(sheet.start) : [];
	$: channelNames = Object.fromEntries((sheet?.channels ?? []).map((c) => [c.id, c.name]));
	$: people = [...(sheet?.members ?? []), ...(sheet?.former ?? [])];
	$: entries = (sheet?.entries ?? []).filter((e) => !person || e.user_id === person);
	$: used = new Set(entries.map((e) => e.code_id));
	// "My work" also lists the viewer's open work with no time yet, so a day is filled in with one click.
	$: rows = (sheet?.codes ?? [])
		.filter((c) => used.has(c.id) || (!channelId && c.tinh_trang === 'mo'))
		.map((code) => {
			const mine = entries.filter((e) => e.code_id === code.id);
			const byDay = days.map((d) =>
				mine.filter((e) => e.ngay === d).reduce((s, e) => s + e.phut, 0)
			);
			return { code, byDay, total: byDay.reduce((s, n) => s + n, 0) };
		});
	$: dayTotals = days.map((d) =>
		entries.filter((e) => e.ngay === d).reduce((s, e) => s + e.phut, 0)
	);
	$: weekTotal = dayTotals.reduce((s, n) => s + n, 0);
	$: loggable = (sheet?.codes ?? []).filter(canLog);
	$: lost = channelId
		? (sheet?.codes ?? []).filter((c) => c.tinh_trang === 'chua_gan' && c.phut > 0)
		: [];
	$: openCodes = (sheet?.codes ?? []).filter((c) => c.tinh_trang === 'mo' && c.item_id);

	const STATE: Record<string, string> = {
		cho_duyet: 'Waiting for approval',
		dong: 'Closed',
		huy: 'Cancelled',
		xoa: 'Deleted',
		chua_gan: 'Not matched to a work item'
	};
	// t('Waiting for approval') t('Closed') t('Cancelled') t('Deleted') t('Not matched to a work item')

	// The work's own window: the progress panel shows it (with its edit button) when the timesheet is one of its tabs.
	let work: WorkCode | null = null;
	const openWork = (code: WorkCode) => {
		if (onOpenWork && code.item_id) onOpenWork(code.item_id);
		else work = code;
	};

	const openCell = (code: WorkCode, day: string) => {
		if (!sheet || day > sheet.today) return;
		if (!canLog(code) && !entries.some((e) => e.code_id === code.id && e.ngay === day)) return;
		logging = { codeId: code.id, day };
	};

	const act = async (action: () => Promise<unknown>, done: string) => {
		busy = true;
		try {
			await action();
			toast.success(done);
			reload();
		} catch (error: any) {
			toast.error(`${error?.detail ?? error}`);
		} finally {
			busy = false;
		}
	};
	const bind = (code: WorkCode) =>
		act(
			() => bindWorkCode(localStorage.token, code.channel_id, code.id, targets[code.id]),
			$i18n.t('Code matched to the work item')
		);
	const saveProjectCode = () =>
		act(
			() => setProjectCode(localStorage.token, channelId ?? '', projectCode.trim()),
			$i18n.t('Project code saved')
		);

	const box =
		'rounded-lg border border-gray-200 bg-transparent px-2 py-1 text-xs text-gray-900 dark:border-gray-700 dark:bg-gray-900 dark:text-gray-100';
	const dark =
		'rounded-lg bg-gray-900 px-2.5 py-1 text-xs text-white disabled:opacity-50 dark:bg-white dark:text-gray-900';
</script>

{#if failed && !sheet}
	<div class="py-6 text-center text-xs text-red-600 dark:text-red-400">{failed}</div>
{:else if !sheet}
	<div class="flex justify-center py-10"><Spinner className="size-5" /></div>
{:else}
	<div class="flex flex-wrap items-center gap-1.5 text-xs">
		<button
			type="button"
			class="size-7 rounded-lg text-base hover:bg-gray-100 dark:hover:bg-gray-800"
			aria-label={$i18n.t('Previous week')}
			on:click={() => (monday = addDays(sheet?.start ?? '', -7))}>‹</button
		>
		<span class="font-medium tabular-nums text-gray-900 dark:text-gray-100"
			>{shortDay(sheet.start)} – {shortDay(sheet.end)}/{sheet.end.slice(0, 4)}</span
		>
		<button
			type="button"
			class="size-7 rounded-lg text-base hover:bg-gray-100 disabled:opacity-30 dark:hover:bg-gray-800"
			aria-label={$i18n.t('Next week')}
			disabled={sheet.end >= sheet.today}
			on:click={() => (monday = addDays(sheet?.start ?? '', 7))}>›</button
		>
		{#if sheet.start !== mondayOf(sheet.today)}
			<button
				type="button"
				class="px-1 text-gray-500 hover:underline"
				on:click={() => (monday = '')}>{$i18n.t('This week')}</button
			>
		{/if}
		{#if sheet.sees_all}
			<select class="{box} max-w-40 pr-7" bind:value={person} aria-label={$i18n.t('Person')}>
				<option value="">{$i18n.t('Everyone')}</option>
				{#each people as member (member.id)}
					<option value={member.id}>{member.name}</option>
				{/each}
			</select>
		{/if}
		<button
			type="button"
			class="{dark} ml-auto"
			disabled={!loggable.length}
			on:click={() => (logging = { codeId: '', day: sheet?.today ?? '' })}
			>+ {$i18n.t('Log time')}</button
		>
	</div>

	{#if failed}
		<div class="text-xs text-red-600 dark:text-red-400">{failed}</div>
	{/if}

	{#if sheet.week}
		<WeekHours week={sheet.week} today={sheet.today} />
	{/if}

	{#if rows.length}
		<div class="overflow-x-auto rounded-xl border border-gray-100 dark:border-gray-800">
			<table class="w-full min-w-[24rem] border-separate border-spacing-0 text-xs">
				<thead>
					<tr class="bg-gray-50 text-gray-500 dark:bg-gray-850 dark:text-gray-400">
						<th
							class="sticky left-0 z-10 min-w-28 bg-gray-50 px-2 py-1.5 text-left font-medium dark:bg-gray-850"
							>{$i18n.t('Work item')}</th
						>
						{#each days as day, i (day)}
							<th
								class="w-8 min-w-8 px-0 py-1.5 text-center font-medium {day === sheet.today
									? 'text-blue-600 dark:text-blue-400'
									: ''}"
								><div>{WEEKDAYS[i]}</div>
								<div class="text-[0.625rem] font-normal tabular-nums" title={shortDay(day)}>
									{+day.slice(8)}
								</div></th
							>
						{/each}
						<th
							class="sticky right-0 z-10 w-11 bg-gray-50 py-1.5 whitespace-nowrap pl-1 pr-2 text-right font-medium dark:bg-gray-850"
							>{$i18n.t('Total')}</th
						>
					</tr>
				</thead>
				<tbody>
					{#each rows as { code, byDay, total } (code.id)}
						<tr class="[&>td]:border-t [&>td]:border-gray-100 dark:[&>td]:border-gray-800">
							<td class="sticky left-0 z-10 max-w-48 bg-white px-2 py-1.5 dark:bg-gray-900">
								<div class="font-mono text-[0.625rem] text-gray-500">
									{code.ma}{#if STATE[code.tinh_trang]}<span class="ml-1 font-sans"
											>· {$i18n.t(STATE[code.tinh_trang])}</span
										>{/if}
								</div>
								{#if code.item_id && code.tinh_trang !== 'chua_gan'}
									<button
										type="button"
										class="line-clamp-2 text-left text-gray-800 hover:underline dark:text-gray-200"
										title={code.ten}
										on:click={() => openWork(code)}>{code.ten}</button
									>
									<button
										type="button"
										class="text-[0.6875rem] text-blue-600 hover:underline dark:text-blue-400"
										title={$i18n.t('Progress and time of this work')}
										on:click={() => openWork(code)}>{$i18n.t('View details')}</button
									>
								{:else}
									<div class="line-clamp-2 text-gray-800 dark:text-gray-200" title={code.ten}>
										{code.ten}
									</div>
								{/if}
								{#if channelNames[code.channel_id]}
									<div class="truncate text-[0.625rem] text-gray-500">
										# {channelNames[code.channel_id]}
									</div>
								{/if}
							</td>
							{#each days as day, i (day)}
								<td class="px-0 py-0.5 text-center">
									<button
										type="button"
										class="h-8 w-full whitespace-nowrap rounded-md text-[0.6875rem] tracking-tight tabular-nums transition enabled:hover:bg-gray-100 dark:enabled:hover:bg-gray-800 {byDay[
											i
										]
											? 'font-medium text-gray-900 dark:text-gray-100'
											: 'text-gray-300 dark:text-gray-600'}"
										disabled={day > sheet.today || (!byDay[i] && !canLog(code))}
										aria-label="{code.ma} {shortDay(day)}: {duration(byDay[i])}"
										on:click={() => openCell(code, day)}
										>{byDay[i] ? duration(byDay[i]) : day > sheet.today ? '' : '·'}</button
									>
								</td>
							{/each}
							<td
								class="sticky right-0 z-10 bg-white whitespace-nowrap pl-1 pr-2 text-right font-medium tabular-nums text-gray-900 dark:bg-gray-900 dark:text-gray-100"
								>{total ? duration(total) : ''}</td
							>
						</tr>
					{/each}
				</tbody>
				<tfoot>
					<tr
						class="font-medium [&>td]:border-t [&>td]:border-gray-200 dark:[&>td]:border-gray-700"
					>
						<td class="sticky left-0 z-10 bg-white px-2 py-1.5 dark:bg-gray-900"
							>{$i18n.t('Total')}</td
						>
						{#each dayTotals as minutes, i (days[i])}
							<td class="whitespace-nowrap text-center text-[0.625rem] tracking-tight tabular-nums"
								>{minutes ? duration(minutes) : ''}</td
							>
						{/each}
						<td
							class="sticky right-0 z-10 bg-white whitespace-nowrap pl-1 pr-2 text-right tabular-nums dark:bg-gray-900"
							>{duration(weekTotal)}</td
						>
					</tr>
				</tfoot>
			</table>
		</div>
	{:else}
		<div class="py-6 text-center text-xs text-gray-500 dark:text-gray-400">
			{$i18n.t('No time recorded this week.')}
		</div>
	{/if}

	{#if lost.length}
		<div class="rounded-xl border border-amber-200 p-3 text-xs dark:border-amber-900/50">
			<div class="font-medium text-amber-800 dark:text-amber-300">
				{$i18n.t('Codes not matched to a work item')} ({lost.length})
			</div>
			<div class="mt-0.5 text-gray-500 dark:text-gray-400">
				{$i18n.t(
					'After the channel was summarized again, the work of these codes was not found for sure. The time recorded is kept; a manager chooses the work item.'
				)}
			</div>
			<ul class="mt-2 flex flex-col gap-2">
				{#each lost as code (code.id)}
					<li class="flex flex-wrap items-center gap-2">
						<span class="min-w-0 flex-1 basis-40 text-gray-800 dark:text-gray-200"
							><span class="font-mono text-[0.6875rem] text-gray-500">{code.ma}</span>
							{code.ten} · {duration(code.phut)}</span
						>
						{#if sheet.can_manage}
							<select
								class="{box} max-w-52"
								bind:value={targets[code.id]}
								aria-label={$i18n.t('Work item')}
							>
								<option value={undefined} disabled>{$i18n.t('Choose a work item')}</option>
								{#each openCodes as target (target.id)}
									<option value={target.item_id}>{target.ma} · {target.ten}</option>
								{/each}
							</select>
							<button
								type="button"
								class={dark}
								disabled={busy || !targets[code.id]}
								on:click={() => bind(code)}>{$i18n.t('Match')}</button
							>
						{/if}
					</li>
				{/each}
			</ul>
		</div>
	{/if}

	{#if channelId && sheet.can_manage}
		<form
			class="flex flex-wrap items-center gap-2 text-xs text-gray-500 dark:text-gray-400"
			on:submit|preventDefault={saveProjectCode}
		>
			<label class="flex items-center gap-2">
				{$i18n.t('Project code')}
				<input class="{box} w-36" maxlength="40" required bind:value={projectCode} />
			</label>
			<button
				type="submit"
				class={dark}
				disabled={busy || !projectCode.trim() || projectCode.trim() === (sheet.project_code ?? '')}
				>{$i18n.t('Save')}</button
			>
			<span class="basis-full text-[0.6875rem]"
				>{$i18n.t(
					'Codes given by K9 start with it ({{example}}). Codes people gave are not changed.',
					{ example: `${projectCode.trim()}-CV001` }
				)}</span
			>
		</form>
	{/if}
{/if}

{#if work}
	<WorkDetailModal
		channelId={work.channel_id}
		itemId={work.item_id ?? ''}
		onChanged={reload}
		onClose={() => (work = null)}
	/>
{/if}

{#if logging && sheet}
	{@const cell = logging}
	<LogTimeModal
		choices={cell.codeId ? sheet.codes.filter((c) => c.id === cell.codeId) : loggable}
		{channelNames}
		codeId={cell.codeId || (loggable.length === 1 ? loggable[0].id : '')}
		day={cell.day}
		workerId={person}
		onClose={() => (logging = null)}
		onSaved={reload}
	/>
{/if}
