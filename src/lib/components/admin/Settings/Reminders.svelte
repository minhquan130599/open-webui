<script lang="ts">
	import { getContext, onMount } from 'svelte';
	import { toast } from 'svelte-sonner';

	import {
		getRemindAdminSchedules,
		getRemindAdminSettings,
		saveRemindAdminSettings,
		setRemindScheduleEnabled,
		type RemindSchedule
	} from '$lib/apis/reminders';
	import Switch from '$lib/components/common/Switch.svelte';
	import AdminSettingRow from './AdminSettingRow.svelte';
	import AdminSettingSection from './AdminSettingSection.svelte';

	const i18n: any = getContext('i18n');

	export let saveHandler: () => void = () => {};

	let values: Record<string, any> | null = null;
	let holidays = '';
	let schedules: RemindSchedule[] = [];
	let filter = '';

	const inputClass =
		'w-full rounded-lg border border-gray-100 bg-transparent px-2.5 py-1.5 text-sm outline-none dark:border-gray-850';

	onMount(async () => {
		try {
			values = await getRemindAdminSettings(localStorage.token);
			holidays = (values['remind.holidays'] ?? []).join(', ');
			schedules = await getRemindAdminSchedules(localStorage.token).catch(() => []);
		} catch (e: any) {
			toast.error(e?.detail ?? String(e));
		}
	});

	const save = async () => {
		if (!values) return;
		try {
			values = await saveRemindAdminSettings(localStorage.token, {
				...values,
				'remind.holidays': holidays.split(/[,\n]/).map((h) => h.trim()).filter(Boolean)
			});
			holidays = (values['remind.holidays'] ?? []).join(', ');
			saveHandler();
		} catch (e: any) {
			toast.error(e?.detail ?? String(e));
		}
	};

	const toggle = async (schedule: RemindSchedule) => {
		try {
			const updated = await setRemindScheduleEnabled(localStorage.token, schedule.id, !schedule.enabled);
			schedules = schedules.map((s) => (s.id === updated.id ? updated : s));
		} catch (e: any) {
			toast.error(e?.detail ?? String(e));
		}
	};

	const when = (ns: number | null) =>
		ns ? new Date(ns / 1e6).toLocaleString('vi-VN', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' }) : '—';

	$: shown = schedules.filter(
		(s) =>
			!filter ||
			[s.name, s.owner.name, ...s.channel_names].some((x) => (x ?? '').toLowerCase().includes(filter.toLowerCase()))
	);
</script>

<form class="flex h-full flex-col justify-between text-sm" on:submit|preventDefault={save}>
	<h2 class="mb-4 text-sm font-medium text-gray-900 dark:text-white">{$i18n.t('settings.admin.reminders.title')}</h2>

	<div class="scrollbar-hover min-h-0 flex-1 overflow-y-auto pr-1.5">
		{#if values}
			<AdminSettingSection title={$i18n.t('General')} first>
				<AdminSettingRow
					label={$i18n.t('Turn on scheduled reminders')}
					description={$i18n.t('Shows Scheduled reminders in the sidebar: makers create reminders there, everybody sees the reminders they receive.')}
					let:labelId
				>
					<Switch ariaLabelledbyId={labelId} bind:state={values['remind.enable']} />
				</AdminSettingRow>
				<label class="flex flex-col gap-1 text-xs text-gray-500">
					{$i18n.t('Who can create reminders')}
					<select class={inputClass} bind:value={values['remind.who']}>
						<option value="managers">{$i18n.t('Channel owners and managers')}</option>
						<option value="members">{$i18n.t('Every channel member')}</option>
						<option value="admins">{$i18n.t('Administrators only')}</option>
					</select>
					<span>{$i18n.t('A maker only reminds the members of the channels they may use. Administrators can remind anybody.')}</span>
				</label>
			</AdminSettingSection>

			<AdminSettingSection title={$i18n.t('Ways to send')}>
				<AdminSettingRow label="Email" description={$i18n.t('Uses the reminder email mailbox (monitor page → Edit configuration).')} let:labelId>
					<Switch ariaLabelledbyId={labelId} bind:state={values['remind.email']} />
				</AdminSettingRow>
				<AdminSettingRow label="Telegram" description={$i18n.t('Sent to people who set an own bot and linked their Telegram, through their own bot.')} let:labelId>
					<Switch ariaLabelledbyId={labelId} bind:state={values['remind.telegram']} />
				</AdminSettingRow>
			</AdminSettingSection>

			<AdminSettingSection title={$i18n.t('Limits')}>
				<div class="grid grid-cols-[repeat(auto-fit,minmax(180px,1fr))] gap-3">
					<label class="flex flex-col gap-1 text-xs text-gray-500">
						{$i18n.t('Reminders per person')}
						<input type="number" min="1" max="100" class={inputClass} bind:value={values['remind.max_schedules']} />
					</label>
					<label class="flex flex-col gap-1 text-xs text-gray-500">
						{$i18n.t('Recipients per reminder')}
						<input type="number" min="1" max="1000" class={inputClass} bind:value={values['remind.max_recipients']} />
					</label>
					<label class="flex flex-col gap-1 text-xs text-gray-500">
						{$i18n.t('Sends per day (per reminder)')}
						<input type="number" min="1" max="24" class={inputClass} bind:value={values['remind.max_sends_per_day']} />
					</label>
				</div>
			</AdminSettingSection>

			<AdminSettingSection title={$i18n.t('Public holidays')}>
				<textarea rows="3" class={inputClass} bind:value={holidays}></textarea>
				<p class="text-xs text-gray-500">
					{$i18n.t('Reminders with "Skip public holidays" are not sent on these days. 04-30 repeats every year; lunar holidays (Tết, Giỗ Tổ) change every year: add their dates, e.g. 2027-02-06.')}
				</p>
			</AdminSettingSection>

			<AdminSettingSection title={$i18n.t('All reminders ({{count}})', { count: schedules.length })}>
				<input class={inputClass} placeholder={$i18n.t('Search by name, maker, channel…')} bind:value={filter} />
				<div class="overflow-x-auto rounded-xl border border-gray-100 dark:border-gray-850">
					<table class="w-full min-w-[640px] text-xs">
						<thead class="bg-gray-50 text-left text-gray-500 dark:bg-gray-850">
							<tr>
								<th class="px-2.5 py-2 font-medium">{$i18n.t('Reminder')}</th>
								<th class="px-2.5 py-2 font-medium">{$i18n.t('Maker')}</th>
								<th class="px-2.5 py-2 font-medium">{$i18n.t('Schedule')}</th>
								<th class="px-2.5 py-2 font-medium">{$i18n.t('Last sent')}</th>
								<th class="px-2.5 py-2 font-medium"></th>
							</tr>
						</thead>
						<tbody>
							{#each shown as s (s.id)}
								<tr class="border-t border-gray-100 dark:border-gray-850">
									<td class="px-2.5 py-2">{s.name}<span class="block text-gray-500">{s.channel_names.map((n) => `#${n}`).join(', ')}</span></td>
									<td class="px-2.5 py-2">{s.owner.name}</td>
									<td class="px-2.5 py-2">{s.when}</td>
									<td class="px-2.5 py-2">
										{#if s.last_run_at}
											<span class={s.last_result?.errors?.length ? 'text-amber-700' : 'text-green-700'}>
												{when(s.last_run_at)} · {$i18n.t('{{count}} people', { count: s.last_result?.people ?? 0 })}
												{#if s.last_result?.errors?.length}<span class="block">{s.last_result.errors[0]}</span>{/if}
											</span>
										{:else}—{/if}
									</td>
									<td class="px-2.5 py-2 text-right">
										<button type="button" class="px-1 {s.enabled ? 'text-red-600' : 'text-blue-700'}" on:click={() => toggle(s)}>
											{s.enabled ? $i18n.t('Pause') : $i18n.t('Turn on again')}
										</button>
									</td>
								</tr>
							{:else}
								<tr><td colspan="5" class="px-2.5 py-3 text-gray-500">{$i18n.t('No reminder yet.')}</td></tr>
							{/each}
						</tbody>
					</table>
				</div>
			</AdminSettingSection>
		{/if}
	</div>
	<div class="flex justify-end pt-6 text-sm font-normal">
		<button
			class="flex h-7 shrink-0 items-center justify-center gap-1.5 rounded-lg bg-gray-900 px-2.5 text-xs font-normal text-white transition hover:bg-black dark:bg-gray-100 dark:text-gray-900 dark:hover:bg-white"
			type="submit"
		>
			{$i18n.t('Save')}
		</button>
	</div>
</form>
