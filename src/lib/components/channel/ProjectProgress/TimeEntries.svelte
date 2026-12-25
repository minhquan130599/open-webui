<script lang="ts">
	// The time recorded on one piece of work, in all and line by line.
	import { getContext } from 'svelte';

	import type { TimeEntry, WorkHistory } from '$lib/apis/tracker';
	import { dayOf, duration } from './timesheet';

	const i18n = getContext<any>('i18n');

	export let work: WorkHistory;
	export let onEdit: (entry: TimeEntry) => void = () => {};

	$: mayChange = (entry: TimeEntry) => work.can_manage || entry.user_id === work.user_id;
	const link =
		'text-gray-500 hover:text-blue-600 hover:underline dark:text-gray-400 dark:hover:text-blue-400';
</script>

<div class="mb-2 flex items-baseline justify-between gap-2">
	<h3 class="font-medium text-gray-900 dark:text-gray-100">{$i18n.t('Time spent')}</h3>
	<span class="font-semibold tabular-nums text-gray-900 dark:text-gray-100"
		>{duration(work.code?.phut ?? 0)}</span
	>
</div>
{#if work.lam_tu}
	<div class="mb-1 flex items-baseline justify-between gap-2 text-xs">
		<span class="text-gray-500 dark:text-gray-400">{$i18n.t('Actually started')}</span>
		<span
			class="tabular-nums text-gray-900 dark:text-gray-100"
			title={$i18n.t('The first day time was recorded on this work')}
			>{dayOf(work.lam_tu, work.today)}</span
		>
	</div>
{/if}
{#if work.entries.length}
	<ul class="divide-y divide-gray-100 text-xs dark:divide-gray-800">
		{#each work.entries as entry (entry.id)}
			<li class="grid grid-cols-[2.75rem_minmax(0,1fr)_auto] items-baseline gap-2 py-2">
				<span class="tabular-nums text-gray-500 dark:text-gray-400"
					>{dayOf(entry.ngay, work.today)}</span
				>
				<div class="min-w-0 break-words text-gray-900 dark:text-gray-100">
					{work.names[entry.user_id] ?? $i18n.t('Former member')}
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
							on:click={() => onEdit(entry)}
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
{#if !work.sees_all && work.code?.phut}
	<div
		class="border-t border-gray-100 pt-2 text-[0.6875rem] text-gray-500 dark:border-gray-800"
	>
		{$i18n.t("You see your own entries; the total is everyone's.")}
	</div>
{/if}
