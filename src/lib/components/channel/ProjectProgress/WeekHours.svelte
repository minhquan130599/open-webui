<script lang="ts">
	// The viewer's week against the hours asked for: what is recorded, the days that are short.
	import { getContext } from 'svelte';

	import type { TimesheetWeek } from '$lib/apis/tracker';
	import { duration, shortDay } from './timesheet';

	const i18n = getContext<any>('i18n');

	export let week: TimesheetWeek;
	export let today: string;

	const WEEKDAYS = ['T2', 'T3', 'T4', 'T5', 'T6'];
</script>

<div class="rounded-xl border border-gray-100 p-3 text-xs dark:border-gray-800">
	<div class="flex flex-wrap items-baseline justify-between gap-2">
		<span class="text-gray-900 dark:text-gray-100"
			>{$i18n.t('Recorded {{done}} of {{need}} in the week', {
				done: duration(week.da),
				need: duration(week.can)
			})}</span
		>
		{#if week.thieu}
			<span class="font-medium text-red-600 dark:text-red-400"
				>{$i18n.t('{{time}} missing', { time: duration(week.thieu) })}</span
			>
		{/if}
	</div>
	<div class="mt-2 grid grid-cols-5 gap-1.5">
		{#each week.ngay.slice(0, 5) as day, i (day.ngay)}
			<div class="min-w-0">
				<div class="truncate text-gray-500 dark:text-gray-400">
					{WEEKDAYS[i]}
					{shortDay(day.ngay)}
				</div>
				<div
					class="tabular-nums {day.thieu
						? 'font-medium text-red-600 dark:text-red-400'
						: day.ngay > today
							? 'text-gray-400 dark:text-gray-600'
							: 'text-gray-900 dark:text-gray-100'}"
				>
					{duration(day.da)}/{duration(day.can)}
				</div>
				{#if day.le}
					<div class="text-gray-500">{$i18n.t('Public holiday')}</div>
				{/if}
			</div>
		{/each}
	</div>
</div>
