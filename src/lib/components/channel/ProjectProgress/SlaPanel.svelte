<script lang="ts">
	// The SLA missed in a month by overdue work, per person, with the manager's exemptions; for the present month also
	// the work K9 is sending emails about. Who sees what is decided by the server (tracker.sla.view).
	import { getContext } from 'svelte';
	import { toast } from 'svelte-sonner';

	import {
		cancelSlaSend,
		exemptSla,
		getSla,
		getSlaFile,
		getSlaSends,
		runSlaNow,
		type SlaLine,
		type SlaSend,
		type SlaView
	} from '$lib/apis/tracker';
	import ConfirmDialog from '$lib/components/common/ConfirmDialog.svelte';
	import Spinner from '$lib/components/common/Spinner.svelte';
	import { shortDay } from './timesheet';

	const i18n = getContext<any>('i18n');

	let view: SlaView | null = null;
	let failed = '';
	let month = ''; // '': the present month, as the server counts it
	let person = '';
	let exempting: SlaLine | null = null;
	let reason = '';
	let busy = false;
	let confirmRun = false;

	let asked = 0;
	const load = async (value: string) => {
		const mine = ++asked;
		failed = '';
		try {
			const data = await getSla(localStorage.token, value || undefined);
			if (mine === asked) view = data;
		} catch (error: any) {
			if (mine === asked) failed = `${error?.detail ?? error}`;
		}
	};
	$: load(month);

	let sends: SlaSend[] = [];
	const loadSends = async () => {
		sends = await getSlaSends(localStorage.token).catch(() => []);
	};
	loadSends();

	const dropSend = async (id: string) => {
		busy = true;
		try {
			await cancelSlaSend(localStorage.token, id);
		} catch (error: any) {
			toast.error(`${error?.detail ?? error}`);
		} finally {
			await loadSends();
			busy = false;
		}
	};

	const exportFile = async () => {
		busy = true;
		try {
			const wanted = month || view?.thang || '';
			const url = URL.createObjectURL(await getSlaFile(localStorage.token, wanted));
			const link = document.createElement('a');
			link.href = url;
			link.download = `bao-cao-sla-${wanted}.xlsx`;
			link.click();
			setTimeout(() => URL.revokeObjectURL(url), 10_000);
		} catch (error: any) {
			toast.error(`${error?.detail ?? error}`);
		} finally {
			busy = false;
		}
	};

	const saveExemption = async (line: SlaLine, text: string) => {
		busy = true;
		try {
			await exemptSla(localStorage.token, line.id, text);
			exempting = null;
			reason = '';
			await load(month);
		} catch (error: any) {
			toast.error(`${error?.detail ?? error}`);
		} finally {
			busy = false;
		}
	};

	const run = async () => {
		busy = true;
		try {
			const done = await runSlaNow(localStorage.token);
			const text = $i18n.t(
				'Emails sent: {{sent}}, failed: {{failed}}, no address: {{skipped}}. SLA missed: {{missed}}.',
				done
			);
			if (done.failed) toast.error(text);
			else toast.success(text);
			await load(month);
		} catch (error: any) {
			toast.error(`${error?.detail ?? error}`);
		} finally {
			busy = false;
		}
	};

	const day = (value: string) => `${shortDay(value)}/${value.slice(0, 4)}`;
	$: missed = (view?.khong_dat ?? []).filter((l) => !person || l.user_id === person);
	const box =
		'rounded-lg border border-gray-200 bg-transparent px-2 py-1 text-xs dark:border-gray-700 dark:bg-gray-900';
	const card =
		'rounded-xl border border-gray-100 bg-white px-3 py-2.5 text-xs dark:border-gray-800 dark:bg-gray-900';
</script>

{#snippet work(line: SlaLine)}
	<div class="font-mono text-[0.625rem] text-gray-500">{line.ma ?? ''} · #{line.kenh}</div>
	<div class="text-sm font-medium text-gray-900 dark:text-gray-100">{line.ten}</div>
	<div class="mt-0.5 text-gray-500 dark:text-gray-400">
		{line.nguoi} · {$i18n.t('Due date')}
		{day(line.han)} · {$i18n.t('Last day to finish')}
		{day(line.han_cuoi)}
	</div>
	<div class="text-gray-500 dark:text-gray-400">
		{$i18n.t('Emails sent')}: {line.email.length}/3{line.email.length
			? ` (${line.email.map((m) => shortDay(m.ngay)).join(', ')})`
			: ''}
	</div>
	{#if line.loi}
		<div class="text-red-600 dark:text-red-400">
			{$i18n.t('Email of {{day}} not sent: {{reason}}', {
				day: shortDay(line.loi.ngay),
				reason: line.loi.ly_do
			})}
		</div>
	{/if}
{/snippet}

<ConfirmDialog
	bind:show={confirmRun}
	title={$i18n.t('Run the SLA check now?')}
	message={$i18n.t(
		'Real emails go to the people whose overdue work is on day 1, 3 or 5 today. What was already sent today is not sent again.'
	)}
	onConfirm={run}
/>

<div class="flex flex-col gap-3">
	<div class="flex flex-wrap items-center gap-2 text-xs">
		<input
			type="month"
			class={box}
			aria-label={$i18n.t('Month')}
			value={month || view?.thang || ''}
			on:change={(e) => (month = e.currentTarget.value)}
		/>
		{#if (view?.theo_nguoi ?? []).length > 1}
			<select class="{box} max-w-48 pr-7" bind:value={person} aria-label={$i18n.t('Person')}>
				<option value="">{$i18n.t('Everyone')}</option>
				{#each view?.theo_nguoi ?? [] as p (p.user_id)}
					<option value={p.user_id}>{p.nguoi} ({p.khong_dat})</option>
				{/each}
			</select>
		{/if}
		<button
			type="button"
			class="{box} ml-auto hover:bg-gray-50 disabled:opacity-50 dark:hover:bg-gray-800"
			disabled={busy || !view}
			on:click={exportFile}>{$i18n.t('Export Excel')}</button
		>
		{#if view?.can_run && view.enable}
			<button
				type="button"
				class="{box} hover:bg-gray-50 disabled:opacity-50 dark:hover:bg-gray-800"
				disabled={busy}
				on:click={() => (confirmRun = true)}>{$i18n.t('Run now')}</button
			>
		{/if}
	</div>

	{#if failed}
		<div class="text-xs text-red-600 dark:text-red-400">{failed}</div>
	{:else if !view}
		<div class="flex justify-center py-10"><Spinner className="size-5" /></div>
	{:else}
		<p class="text-xs text-gray-500 dark:text-gray-400">
			{#if view.enable && view.start}
				{$i18n.t(
					'Work not done 5 working days after its due date misses the SLA. Emails go out on working days 1, 3 and 5. Counted for due dates from {{day}}.',
					{ day: day(view.start) }
				)}
			{:else}
				{$i18n.t('The SLA is switched off.')}
			{/if}
		</p>

		{#if sends.length}
			<h2 class="text-sm font-medium text-gray-900 dark:text-gray-100">
				{$i18n.t('Reports to be emailed')} ({sends.length})
			</h2>
			{#each sends as send (send.id)}
				<div class="{card} flex items-start justify-between gap-3">
					<div class="min-w-0">
						<div class="text-sm text-gray-900 dark:text-gray-100">{send.lich}</div>
						<div class="break-words text-gray-500 dark:text-gray-400">
							{send.thang === 'previous'
								? $i18n.t('Report of the month before')
								: send.thang === 'current'
									? $i18n.t('Report of that month')
									: $i18n.t('Report of {{month}}', { month: send.thang })} · {send.den.join(', ')}
						</div>
						{#if send.loi}
							<div class="text-red-600 dark:text-red-400">
								{$i18n.t('Not sent: {{reason}}', { reason: send.loi })}
							</div>
						{/if}
					</div>
					<button
						type="button"
						class="shrink-0 text-blue-600 hover:underline disabled:opacity-50 dark:text-blue-400"
						disabled={busy}
						on:click={() => dropSend(send.id)}
						>{send.dang_bat ? $i18n.t('Cancel') : $i18n.t('Remove')}</button
					>
				</div>
			{/each}
		{/if}

		<h2 class="text-sm font-medium text-gray-900 dark:text-gray-100">
			{$i18n.t('SLA missed')} ({missed.filter((l) => !l.mien_tru).length})
		</h2>
		{#each missed as line (line.id)}
			<div class={card}>
				<div class="flex items-start justify-between gap-3">
					<div class="min-w-0">{@render work(line)}</div>
					<span
						class="shrink-0 rounded-full px-2 py-0.5 {line.mien_tru
							? 'bg-gray-100 text-gray-600 dark:bg-gray-800 dark:text-gray-300'
							: 'bg-red-50 text-red-700 dark:bg-red-950 dark:text-red-300'}"
						>{line.mien_tru ? $i18n.t('Exempted') : $i18n.t('SLA missed')}</span
					>
				</div>
				<div class="mt-1 text-gray-700 dark:text-gray-300">
					{#if line.tinh_trang === 'hoan_thanh'}
						{$i18n.t('Done late')}{line.hoan_thanh_luc ? ` (${day(line.hoan_thanh_luc)})` : ''}
					{:else if line.tinh_trang === 'da_huy'}
						{$i18n.t('Cancelled')}
					{:else}
						{$i18n.t('Not completed')}
					{/if}
				</div>
				{#if !line.mien_tru && (line.thieu_email || line.xong_truoc)}
					<div class="mt-1 text-amber-700 dark:text-amber-400">
						{#if line.thieu_email}{$i18n.t(
								'Fewer than 3 emails were sent: consider an exemption.'
							)}{/if}
						{#if line.xong_truoc}{$i18n.t(
								'It is now reported done before the last day: consider an exemption.'
							)}{/if}
					</div>
				{/if}
				{#if line.mien_tru}
					<div class="mt-1 text-gray-500">{line.mien_tru.ten}: {line.mien_tru.ly_do}</div>
				{/if}
				{#if line.can_exempt}
					{#if exempting?.id === line.id}
						<div class="mt-2 flex gap-2">
							<input
								class="{box} min-w-0 flex-1"
								maxlength="500"
								placeholder={$i18n.t('Reason')}
								aria-label={$i18n.t('Reason')}
								bind:value={reason}
							/>
							<button
								type="button"
								class="{box} disabled:opacity-50"
								disabled={busy || !reason.trim()}
								on:click={() => saveExemption(line, reason.trim())}>{$i18n.t('Save')}</button
							>
							<button type="button" class={box} on:click={() => (exempting = null)}
								>{$i18n.t('Cancel')}</button
							>
						</div>
					{:else}
						<button
							type="button"
							class="mt-1.5 text-blue-600 hover:underline disabled:opacity-50 dark:text-blue-400"
							disabled={busy}
							on:click={() => {
								if (line.mien_tru) saveExemption(line, '');
								else {
									exempting = line;
									reason = '';
								}
							}}>{line.mien_tru ? $i18n.t('Take back the exemption') : $i18n.t('Exempt')}</button
						>
					{/if}
				{/if}
			</div>
		{:else}
			<div class="text-xs text-gray-500">{$i18n.t('No SLA missed this month.')}</div>
		{/each}

		{#if view.dang_nhac.length}
			<h2 class="mt-2 text-sm font-medium text-gray-900 dark:text-gray-100">
				{$i18n.t('Overdue, being reminded')} ({view.dang_nhac.length})
			</h2>
			{#each view.dang_nhac as line (line.id)}
				<div class={card}>{@render work(line)}</div>
			{/each}
		{/if}

		{#if view.khong_tinh.length}
			<h2 class="mt-2 text-sm font-medium text-gray-900 dark:text-gray-100">
				{$i18n.t('Not counted: nobody with an account is in charge')} ({view.khong_tinh.length})
			</h2>
			{#each view.khong_tinh as item, i (i)}
				<div class={card}>
					<a class="text-gray-500 hover:underline" href="/channels/{item.channel_id}"
						>#{item.kenh}</a
					>
					<div class="text-sm text-gray-900 dark:text-gray-100">{item.ten}</div>
					<div class="text-gray-500">
						{item.phu_trach.join(', ')}
						{$i18n.t('Due date')}
						{day(item.han)}
					</div>
				</div>
			{/each}
		{/if}
	{/if}
</div>
