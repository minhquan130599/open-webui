<script lang="ts">
	// The time spent on one piece of work: every line recorded, and the button to record more.
	import { getContext } from 'svelte';

	import { getWorkHistory, type TimeEntry, type WorkHistory } from '$lib/apis/tracker';
	import Spinner from '$lib/components/common/Spinner.svelte';
	import LogTimeModal from './LogTimeModal.svelte';
	import TimeEntries from './TimeEntries.svelte';

	const i18n = getContext<any>('i18n');

	export let channelId: string;
	export let itemId: string;
	export let onChanged: () => void = () => {};
	export let onClose: () => void = () => {};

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
	$: load(channelId, itemId);
</script>

<svelte:window on:keydown={(e) => e.key === 'Escape' && !logging && onClose()} />

<div
	class="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4"
	role="presentation"
	on:click|self={onClose}
>
	<div
		class="flex max-h-[85vh] w-full max-w-md flex-col overflow-hidden rounded-2xl bg-white text-sm shadow-xl dark:bg-gray-900"
		role="dialog"
		aria-modal="true"
		aria-label={$i18n.t('Time spent')}
	>
		<header
			class="flex shrink-0 items-start justify-between gap-3 border-b border-gray-100 px-4 py-3 dark:border-gray-800"
		>
			<div class="min-w-0">
				{#if work?.code}
					<div class="break-all font-mono text-xs text-gray-500 dark:text-gray-400">
						{work.code.ma}
					</div>
				{/if}
				<h2 class="break-words font-medium leading-snug text-gray-900 dark:text-gray-100">
					{work?.item.ten ?? $i18n.t('Time spent')}
				</h2>
			</div>
			<button
				type="button"
				class="-mr-1 shrink-0 rounded-lg px-2 text-xl leading-6 text-gray-500 hover:bg-gray-100 hover:text-gray-900 dark:hover:bg-gray-800 dark:hover:text-white"
				aria-label={$i18n.t('Close')}
				on:click={onClose}>×</button
			>
		</header>
		<div class="min-h-0 flex-1 overflow-y-auto px-4 py-3">
			{#if failed}
				<div class="text-xs text-red-600 dark:text-red-400">{failed}</div>
			{:else if !work}
				<div class="flex justify-center py-8"><Spinner className="size-5" /></div>
			{:else}
				<TimeEntries {work} onEdit={(entry) => (logging = { day: entry.ngay, entry })} />
			{/if}
		</div>
		{#if work?.can_log}
			{@const today = work.today}
			<footer class="flex shrink-0 justify-end border-t border-gray-100 px-4 py-3 dark:border-gray-800">
				<button
					type="button"
					class="rounded-lg bg-gray-900 px-3 py-1.5 text-xs text-white hover:bg-gray-700 dark:bg-white dark:text-gray-900 dark:hover:bg-gray-200"
					on:click={() => (logging = { day: today })}>{$i18n.t('Log time')}</button
				>
			</footer>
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
		onSaved={() => {
			load(channelId, itemId);
			onChanged();
		}}
	/>
{/if}
