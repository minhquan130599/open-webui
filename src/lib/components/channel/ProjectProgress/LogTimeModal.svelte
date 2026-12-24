<script lang="ts">
	// Record time on a piece of work, and change or delete what was recorded on it that day. Nothing here touches the
	// progress (status, percentage, deadline).
	import { getContext } from 'svelte';
	import { toast } from 'svelte-sonner';

	import {
		addTimeEntry,
		deleteTimeEntry,
		editTimeEntry,
		getTimesheet,
		type TimeEntry,
		type Timesheet,
		type WorkCode
	} from '$lib/apis/tracker';
	import { duration } from './timesheet';

	const i18n = getContext<any>('i18n');

	// The work to choose from; one only: it is shown, not chosen.
	export let choices: Pick<WorkCode, 'id' | 'channel_id' | 'ma' | 'ten'>[];
	export let channelNames: Record<string, string> = {};
	export let codeId = '';
	export let day: string;
	// Who did the work, first shown (managers may choose a member); empty: the viewer.
	export let workerId = '';
	// The entry to change, when one was chosen; else a new one is written.
	export let entryId = '';
	export let onClose: () => void = () => {};
	export let onSaved: () => void = () => {};

	let hours: number | null = null;
	let minutes: number | null = null;
	let note = '';
	let editing: TimeEntry | null = null;
	let sheet: Timesheet | null = null;
	let failed = '';
	let saving = false;

	$: chosen = choices.find((c) => c.id === codeId) ?? null;
	$: channelId = chosen?.channel_id ?? '';

	let asked = 0;
	const load = async (channel: string, date: string) => {
		const mine = ++asked;
		sheet = null;
		failed = '';
		if (!channel || !date) return;
		try {
			const data = await getTimesheet(localStorage.token, channel, date, date);
			if (mine !== asked) return; // another work or day was chosen meanwhile
			sheet = data;
			const wanted = entryId && data.entries.find((e) => e.id === entryId);
			if (wanted) edit(wanted);
			if (!workerId || !data.members?.some((m) => m.id === workerId)) workerId = data.user_id;
		} catch (error: any) {
			if (mine === asked) failed = `${error?.detail ?? error}`;
		}
	};
	$: load(channelId, day);

	$: names = Object.fromEntries(
		[...(sheet?.members ?? []), ...(sheet?.former ?? [])].map((m) => [m.id, m.name])
	);
	$: entries = (sheet?.entries ?? []).filter((e) => e.code_id === codeId);
	$: dayTotal = (sheet?.entries ?? [])
		.filter((e) => e.user_id === (workerId || sheet?.user_id))
		.reduce((sum, e) => sum + e.phut, 0);

	const reset = () => {
		editing = null;
		hours = null;
		minutes = null;
		note = '';
	};
	const edit = (entry: TimeEntry) => {
		editing = entry;
		hours = Math.floor(entry.phut / 60) || null;
		minutes = entry.phut % 60 || null;
		note = entry.ghi_chu;
	};

	const save = async () => {
		if (!chosen) {
			toast.error($i18n.t('Choose a work item'));
			return;
		}
		const total = Math.round((hours ?? 0) * 60 + (minutes ?? 0));
		if (total < 1 || total > 1440) {
			toast.error($i18n.t('Time must be from 1 minute to 24 hours'));
			return;
		}
		saving = true;
		try {
			if (editing) {
				await editTimeEntry(localStorage.token, chosen.channel_id, editing.id, {
					phut: total,
					ghi_chu: note
				});
			} else {
				await addTimeEntry(localStorage.token, chosen.channel_id, {
					code_id: chosen.id,
					ngay: day,
					phut: total,
					ghi_chu: note,
					...(sheet?.can_manage && workerId ? { user_id: workerId } : {})
				});
			}
			toast.success($i18n.t('Time saved'));
			onSaved();
			onClose();
		} catch (error: any) {
			toast.error(`${error?.detail ?? error}`);
		} finally {
			saving = false;
		}
	};

	const remove = async (entry: TimeEntry) => {
		saving = true;
		try {
			await deleteTimeEntry(localStorage.token, entry.channel_id, entry.id);
			if (editing?.id === entry.id) reset();
			toast.success($i18n.t('Time entry deleted'));
			onSaved();
			await load(channelId, day);
		} catch (error: any) {
			toast.error(`${error?.detail ?? error}`);
		} finally {
			saving = false;
		}
	};

	const input =
		'w-full rounded-lg border border-gray-200 bg-transparent px-2 py-1.5 text-sm text-gray-900 dark:border-gray-700 dark:bg-gray-900 dark:text-gray-100';
</script>

<svelte:window on:keydown={(e) => e.key === 'Escape' && onClose()} />

<div
	class="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4"
	role="presentation"
	on:click|self={onClose}
>
	<div
		class="flex max-h-[90vh] w-full max-w-md flex-col gap-3 overflow-y-auto rounded-2xl bg-white p-4 text-sm shadow-xl dark:bg-gray-900"
		role="dialog"
		aria-modal="true"
		aria-label={$i18n.t('Log time')}
	>
		<div class="font-medium text-gray-900 dark:text-gray-100">
			{editing ? $i18n.t('Edit time entry') : $i18n.t('Log time')}
		</div>
		{#if choices.length === 1}
			<div class="text-gray-800 dark:text-gray-200">
				<span class="mr-1 font-mono text-xs text-gray-500">{choices[0].ma}</span>{choices[0].ten}
			</div>
		{:else}
			<label class="flex flex-col gap-1 text-xs text-gray-500">
				{$i18n.t('Work item')}
				<select class={input} bind:value={codeId} on:change={reset}>
					<option value="" disabled>{$i18n.t('Choose a work item')}</option>
					{#each choices as code (code.id)}
						<option value={code.id}
							>{code.ma} · {code.ten}{channelNames[code.channel_id]
								? ` (${channelNames[code.channel_id]})`
								: ''}</option
						>
					{/each}
				</select>
			</label>
		{/if}
		<!-- Whose time it is: a manager chooses, the others see that it is their own. -->
		{#if sheet?.can_manage && !editing}
			<label class="flex flex-col gap-1 text-xs text-gray-500">
				{$i18n.t('Who did the work')}
				<select class={input} bind:value={workerId}>
					{#each sheet.members ?? [] as member (member.id)}
						<option value={member.id}
							>{member.name}{member.id === sheet.user_id ? ` (${$i18n.t('You')})` : ''}</option
						>
					{/each}
				</select>
			</label>
		{:else if sheet}
			{@const worker = editing?.user_id ?? sheet.user_id}
			<div class="text-xs text-gray-500">
				{$i18n.t('Who did the work')}:
				<span class="text-gray-900 dark:text-gray-100"
					>{names[worker] ?? $i18n.t('Former member')}{worker === sheet.user_id
						? ` (${$i18n.t('You')})`
						: ''}</span
				>
			</div>
		{/if}
		<div class="grid grid-cols-[1fr_4.5rem_4.5rem] gap-2">
			<label class="flex flex-col gap-1 text-xs text-gray-500">
				{$i18n.t('Date')}
				<input
					type="date"
					class={input}
					value={day}
					max={sheet?.today}
					on:change={(e) => {
						if (!e.currentTarget.value) return;
						day = e.currentTarget.value;
						reset();
					}}
				/>
			</label>
			<label class="flex flex-col gap-1 text-xs text-gray-500">
				{$i18n.t('Hours')}
				<input type="number" min="0" max="24" class={input} placeholder="0" bind:value={hours} />
			</label>
			<label class="flex flex-col gap-1 text-xs text-gray-500">
				{$i18n.t('Minutes')}
				<input type="number" min="0" max="59" class={input} placeholder="0" bind:value={minutes} />
			</label>
		</div>
		<label class="flex flex-col gap-1 text-xs text-gray-500">
			{$i18n.t('Note')}
			<textarea class={input} rows="2" maxlength="500" bind:value={note}></textarea>
		</label>
		{#if failed}
			<div class="text-xs text-red-600 dark:text-red-400">{failed}</div>
		{:else if dayTotal}
			<div class="text-xs text-gray-500">
				{$i18n.t('Recorded this day in this project: {{time}}', { time: duration(dayTotal) })}
			</div>
		{/if}
		<div class="flex justify-end gap-2">
			{#if editing}
				<button type="button" class="mr-auto px-2 py-1.5 text-xs text-gray-500" on:click={reset}
					>{$i18n.t('New entry')}</button
				>
			{/if}
			<button type="button" class="px-3 py-1.5 text-gray-500" on:click={onClose}
				>{$i18n.t('Cancel')}</button
			>
			<button
				type="button"
				class="rounded-lg bg-gray-900 px-3 py-1.5 text-white disabled:opacity-50 dark:bg-white dark:text-gray-900"
				disabled={saving || !chosen}
				on:click={save}>{$i18n.t('Save')}</button
			>
		</div>
		{#if entries.length}
			<div class="border-t border-gray-100 pt-2 dark:border-gray-800">
				<div class="mb-1 text-xs font-medium text-gray-700 dark:text-gray-300">
					{$i18n.t('Recorded on this work this day')}
				</div>
				<ul class="flex flex-col gap-1">
					{#each entries as entry (entry.id)}
						<li class="flex items-start gap-2 text-xs">
							<span class="w-10 shrink-0 font-medium tabular-nums text-gray-900 dark:text-gray-100"
								>{duration(entry.phut)}</span
							>
							<span class="min-w-0 flex-1 break-words text-gray-600 dark:text-gray-300">
								{#if sheet?.sees_all}<span class="text-gray-500"
										>{names[entry.user_id] ?? $i18n.t('Former member')}{entry.ghi_chu
											? ': '
											: ''}</span
									>{/if}{entry.ghi_chu}
								{#if entry.tep}<div class="truncate text-[0.6875rem] text-gray-500" title={entry.tep}>
										{$i18n.t('From {{file}}', { file: entry.tep })}
									</div>{/if}
							</span>
							{#if sheet?.can_manage || entry.user_id === sheet?.user_id}
								<button
									type="button"
									class="shrink-0 text-gray-500 hover:underline"
									disabled={saving}
									on:click={() => edit(entry)}>{$i18n.t('Edit')}</button
								>
								<button
									type="button"
									class="shrink-0 text-red-600 hover:underline dark:text-red-400"
									disabled={saving}
									on:click={() => remove(entry)}>{$i18n.t('Delete')}</button
								>
							{/if}
						</li>
					{/each}
				</ul>
			</div>
		{/if}
	</div>
</div>
