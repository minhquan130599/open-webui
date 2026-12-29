<script lang="ts">
	// The weekly email to people whose timesheet is short of the week's hours (tracker.timesheet_week).
	import { getContext, onMount } from 'svelte';
	import { toast } from 'svelte-sonner';

	import {
		getTimesheetWeekSettings,
		previewTimesheetWeek,
		testTimesheetWeek,
		updateTimesheetWeekSettings,
		type TimesheetWeekPreview,
		type TimesheetWeekSettings
	} from '$lib/apis/tracker';
	import Switch from '$lib/components/common/Switch.svelte';
	import { duration, shortDay } from '$lib/components/channel/ProjectProgress/timesheet';
	import AdminSettingRow from './AdminSettingRow.svelte';

	const i18n: any = getContext('i18n');

	let settings: TimesheetWeekSettings | null = null;
	let saved = '';
	let some = false; // only the chosen channels
	let query = '';
	let preview: TimesheetWeekPreview | null = null;
	let busy = false;

	const print = (v: TimesheetWeekSettings) =>
		JSON.stringify([v.enable, v.hours, v.when, v.time, v.channels]);
	const keep = (value: TimesheetWeekSettings) => {
		settings = value;
		some = value.channels.length > 0;
		saved = print(value);
	};

	onMount(async () => {
		try {
			keep(await getTimesheetWeekSettings(localStorage.token));
		} catch {
			settings = null; // tracker disabled on this server
		}
	});

	// Called by the General settings form when the admin saves.
	export const save = async () => {
		if (!settings) return;
		if (some && !settings.channels.length) {
			throw new Error($i18n.t('Timesheet reminder: choose at least one channel'));
		}
		const next = { ...settings, channels: some ? settings.channels : [] };
		if (print(next) === saved) return;
		try {
			keep(await updateTimesheetWeekSettings(localStorage.token, next));
			preview = null;
		} catch (error: any) {
			throw new Error(
				typeof error?.detail === 'string'
					? error.detail
					: $i18n.t('Timesheet reminder: check the hours and the time')
			);
		}
	};

	const act = async (action: () => Promise<unknown>) => {
		busy = true;
		try {
			await action();
		} catch (error: any) {
			toast.error(`${error?.detail ?? error}`);
		} finally {
			busy = false;
		}
	};
	const look = () =>
		act(async () => {
			preview = await previewTimesheetWeek(localStorage.token);
		});
	const test = () =>
		act(async () => {
			const { email } = await testTimesheetWeek(localStorage.token);
			toast.success($i18n.t('Sent to: {{list}}', { list: email }));
		});

	$: found = (settings?.known ?? []).filter((c) =>
		c.name.toLowerCase().includes(query.trim().toLowerCase())
	);
	const input =
		'rounded-lg bg-transparent border border-gray-200 dark:border-gray-800 px-2 py-1 text-xs outline-none';
	const label = 'text-gray-500 dark:text-gray-500';
	const button =
		'rounded-lg border border-gray-200 px-2 py-1 text-xs hover:bg-gray-50 disabled:opacity-50 dark:border-gray-800 dark:hover:bg-gray-850';
</script>

{#if settings}
	<AdminSettingRow
		label={$i18n.t('Weekly timesheet reminder')}
		description={$i18n.t(
			'Emails people whose timesheet is short of the week’s hours, with the days that are short. Public holidays are taken off. System admins are not asked.'
		)}
		labelClassName={label}
		let:labelId
	>
		<Switch bind:state={settings.enable} ariaLabelledbyId={labelId} />
	</AdminSettingRow>
	{#if settings.enable}
		<AdminSettingRow
			label={$i18n.t('Timesheet reminder: hours a week')}
			labelClassName={label}
			let:labelId
		>
			<input
				type="number"
				min="1"
				max="100"
				step="0.5"
				required
				bind:value={settings.hours}
				aria-labelledby={labelId}
				class="{input} w-20"
			/>
		</AdminSettingRow>
		<AdminSettingRow
			label={$i18n.t('Timesheet reminder: sent on')}
			description={$i18n.t('On a holiday it goes out the next working day.')}
			labelClassName={label}
			let:labelId
		>
			<div class="flex gap-2">
				<select bind:value={settings.when} aria-labelledby={labelId} class="{input} pr-7">
					<option value="fri">{$i18n.t('Friday, for this week')}</option>
					<option value="mon">{$i18n.t('Monday, for the week before')}</option>
				</select>
				<input
					type="time"
					required
					bind:value={settings.time}
					aria-label={$i18n.t('Timesheet reminder: sent on')}
					class={input}
				/>
			</div>
		</AdminSettingRow>
		<AdminSettingRow
			label={$i18n.t('Timesheet reminder: people of')}
			labelClassName={label}
			let:labelId
		>
			<select bind:value={some} aria-labelledby={labelId} class="{input} pr-7">
				<option value={false}>{$i18n.t('Every project')}</option>
				<option value={true}
					>{$i18n.t('Only the chosen channels')} ({settings.channels.length})</option
				>
			</select>
		</AdminSettingRow>
		{#if some}
			<div class="flex flex-col gap-2">
				<input
					type="search"
					bind:value={query}
					placeholder={$i18n.t('Search channels')}
					aria-label={$i18n.t('Search channels')}
					class={input}
				/>
				<div class="max-h-48 overflow-y-auto text-xs text-gray-700 dark:text-gray-300">
					{#each found as channel (channel.id)}
						<label class="flex items-center gap-2 py-1">
							<input type="checkbox" value={channel.id} bind:group={settings.channels} />
							<span class="truncate">#{channel.name}</span>
						</label>
					{:else}
						<div class="text-gray-500">{$i18n.t('No results found')}</div>
					{/each}
				</div>
			</div>
		{/if}
		<div class="flex flex-wrap items-center gap-2 text-xs">
			<button type="button" class={button} disabled={busy} on:click={look}
				>{$i18n.t('See who is short now')}</button
			>
			<button type="button" class={button} disabled={busy} on:click={test}
				>{$i18n.t('Send me a test email')}</button
			>
			<span class="text-gray-500">{$i18n.t('Both use the saved settings.')}</span>
		</div>
		{#if preview}
			<div class="text-xs text-gray-700 dark:text-gray-300">
				<div class="font-medium">
					{$i18n.t('Week of {{day}}: {{short}} of {{all}} people are short', {
						day: shortDay(preview.tuan),
						short: preview.thieu.length,
						all: preview.so_nguoi
					})}
				</div>
				<ul class="mt-1 max-h-60 overflow-y-auto">
					{#each preview.thieu as person (person.user_id)}
						<li class="py-1">
							{person.ten} · {duration(person.da)}/{duration(person.can)} ·
							<span class="text-red-600 dark:text-red-400"
								>{$i18n.t('{{time}} missing', { time: duration(person.thieu) })}</span
							>
							({person.ngay
								.filter((d) => d.thieu)
								.map((d) => shortDay(d.ngay))
								.join(', ')}){#if person.tat_email}
								· {$i18n.t('turned reminder emails off')}{/if}
						</li>
					{/each}
				</ul>
			</div>
		{/if}
	{/if}
{/if}
