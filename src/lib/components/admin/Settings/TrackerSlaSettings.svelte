<script lang="ts">
	// The SLA of overdue work (tracker.sla): on or off, from which due date, when its emails go out, in which channels.
	import { getContext, onMount } from 'svelte';

	import { getSlaSettings, updateSlaSettings, type SlaSettings } from '$lib/apis/tracker';
	import Switch from '$lib/components/common/Switch.svelte';
	import AdminSettingRow from './AdminSettingRow.svelte';

	const i18n: any = getContext('i18n');

	let settings: SlaSettings | null = null;
	let saved = '';
	let some = false; // only the chosen channels
	let query = '';

	const keep = (value: SlaSettings) => {
		settings = value;
		some = value.channels.length > 0;
		saved = JSON.stringify([value.enable, value.start, value.time, value.channels]);
	};

	onMount(async () => {
		try {
			keep(await getSlaSettings(localStorage.token));
		} catch {
			settings = null; // tracker disabled on this server
		}
	});

	// Called by the General settings form when the admin saves.
	export const save = async () => {
		if (!settings) return;
		if (some && !settings.channels.length) {
			throw new Error($i18n.t('SLA: choose at least one channel'));
		}
		const next = {
			...settings,
			start: settings.start || null,
			channels: some ? settings.channels : []
		};
		if (JSON.stringify([next.enable, next.start, next.time, next.channels]) === saved) return;
		try {
			keep(await updateSlaSettings(localStorage.token, next));
		} catch (error: any) {
			throw new Error(error?.detail ?? `${error}`);
		}
	};

	$: found = (settings?.known ?? []).filter((c) =>
		c.name.toLowerCase().includes(query.trim().toLowerCase())
	);
	const input =
		'rounded-lg bg-transparent border border-gray-200 dark:border-gray-800 px-2 py-1 text-xs outline-none';
	const label = 'text-gray-500 dark:text-gray-500';
</script>

{#if settings}
	<AdminSettingRow
		label={$i18n.t('SLA of overdue work')}
		description={$i18n.t(
			'Emails the people in charge on working days 1, 3 and 5 after the due date, then records the SLA as missed. Real emails go out, also to people who turned reminder emails off.'
		)}
		labelClassName={label}
		let:labelId
	>
		<Switch bind:state={settings.enable} ariaLabelledbyId={labelId} />
	</AdminSettingRow>
	{#if settings.enable}
		<AdminSettingRow
			label={$i18n.t('SLA: count due dates from')}
			description={$i18n.t(
				'Work due before this day is not counted. Empty: the day it is switched on.'
			)}
			labelClassName={label}
			let:labelId
		>
			<input type="date" bind:value={settings.start} aria-labelledby={labelId} class={input} />
		</AdminSettingRow>
		<AdminSettingRow label={$i18n.t('SLA: email time')} labelClassName={label} let:labelId>
			<input
				type="time"
				required
				bind:value={settings.time}
				aria-labelledby={labelId}
				class={input}
			/>
		</AdminSettingRow>
		<AdminSettingRow label={$i18n.t('SLA: channels')} labelClassName={label} let:labelId>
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
	{/if}
{/if}
