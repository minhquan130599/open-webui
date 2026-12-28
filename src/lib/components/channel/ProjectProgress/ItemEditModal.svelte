<script lang="ts">
	// Change a work item by hand, or add one (item null). Only the fields changed are sent; the change is logged,
	// announced in the channel and kept when the tracker reads the channel again (a message sent later still wins).
	// Below the form: the item's changes by hand, newest first.
	import { getContext, onMount } from 'svelte';
	import { toast } from 'svelte-sonner';

	import {
		addTrackerItem,
		editTrackerItem,
		getTrackerEdits,
		type TrackerEdit,
		type TrackerItemFields,
		type TrackerWorkItem
	} from '$lib/apis/tracker';

	const i18n = getContext<any>('i18n');

	export let channelId: string;
	export let item: TrackerWorkItem | null = null;
	// A member at the 'thanh_vien' level changes only the report fields of the work given to them.
	export let reportOnly = false;
	// The channel's members, to choose who does the work (not shown with reportOnly).
	export let members: { id: string; name: string; email?: string }[] = [];
	export let onClose: () => void = () => {};
	export let onSaved: () => void = () => {};

	const STATUSES: [TrackerWorkItem['trang_thai'], string][] = [
		['chua_bat_dau', 'Not started'],
		['dang_lam', 'In progress'],
		['bi_chan', 'Blocked'],
		['tam_dung', 'Paused'],
		['hoan_thanh', 'Completed']
	];

	let ten = item?.ten ?? '';
	let ma = item?.ma_viec ?? '';
	let batDau = item?.bat_dau ?? '';
	let han = item?.han ?? '';
	let hanGio = item?.han_gio ?? '';
	let trangThai: TrackerWorkItem['trang_thai'] = item?.trang_thai ?? 'chua_bat_dau';
	let tienDo: string = item?.tien_do === null || item?.tien_do === undefined ? '' : String(item.tien_do);
	let vuongMac = item?.vuong_mac ?? '';
	const startOwners = [...(item?.phu_trach_ids ?? [])];
	let ownerIds: string[] = [...startOwners];
	let ownerQuery = '';
	// Names the AI read that match no account: shown, so changing the owners is a deliberate choice.
	const unlinked = (item?.phu_trach ?? []).filter((n) => !Object.keys(item?.phu_trach_links ?? {}).includes(n));
	const fold = (text: string) =>
		(text || '')
			.toLowerCase()
			.normalize('NFD')
			.replace(/[̀-ͯ]/g, '')
			.replace(/đ/g, 'd');
	$: shownMembers = members.filter(
		(m) =>
			ownerIds.includes(m.id) ||
			!ownerQuery.trim() ||
			fold(`${m.name} ${m.email ?? ''}`).includes(fold(ownerQuery.trim()))
	);
	let saving = false;
	let history: TrackerEdit[] | null = null;

	const changed = (): TrackerItemFields => {
		const fields: TrackerItemFields = {};
		const progress = tienDo === '' ? null : Number(tienDo);
		if (!reportOnly && ten.trim() !== (item?.ten ?? '')) fields.ten = ten.trim();
		if (!reportOnly && ma.trim() !== (item?.ma_viec ?? '')) fields.ma = ma.trim();
		if ((batDau || null) !== (item?.bat_dau ?? null)) fields.bat_dau = batDau || null;
		if ((han || null) !== (item?.han ?? null)) fields.han = han || null;
		if ((hanGio || null) !== (item?.han_gio ?? null)) fields.han_gio = hanGio || null;
		if (trangThai !== (item?.trang_thai ?? 'chua_bat_dau')) fields.trang_thai = trangThai;
		if (progress !== (item?.tien_do ?? null)) fields.tien_do = progress;
		if ((vuongMac.trim() || null) !== (item?.vuong_mac ?? null)) fields.vuong_mac = vuongMac.trim() || null;
		if (!reportOnly && [...ownerIds].sort().join() !== [...startOwners].sort().join()) {
			fields.phu_trach_ids = ownerIds;
		}
		return fields;
	};

	const save = async () => {
		const fields = changed();
		if (tienDo !== '' && !(Number(tienDo) >= 0 && Number(tienDo) <= 100)) {
			toast.error($i18n.t('Progress must be a number from 0 to 100'));
			return;
		}
		saving = true;
		try {
			if (item) {
				if (!Object.keys(fields).length) {
					onClose();
					return;
				}
				const saved = await editTrackerItem(localStorage.token, channelId, item.id, fields);
				if (saved?.cho_duyet)
					toast.info(
						$i18n.t('The work is overdue: the new due date waits for a channel manager to approve it.')
					);
				else toast.success($i18n.t('Work item updated'));
			} else {
				if (!ten.trim()) {
					toast.error($i18n.t('The work item needs a name'));
					return;
				}
				await addTrackerItem(localStorage.token, channelId, { ...fields, ten: ten.trim() });
				toast.success($i18n.t('Work item added'));
			}
			onSaved();
			onClose();
		} catch (error: any) {
			toast.error(`${error?.detail ?? error}`);
		} finally {
			saving = false;
		}
	};

	onMount(async () => {
		if (!item) return;
		history = await getTrackerEdits(localStorage.token, channelId, item.id).catch(() => []);
	});

	const when = (ns: number) => new Date(ns / 1e6).toLocaleString('vi-VN');
	const input =
		'w-full rounded-lg border border-gray-200 bg-transparent px-2 py-1.5 text-sm text-gray-900 dark:border-gray-700 dark:text-gray-100';
</script>

<div
	class="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4"
	role="presentation"
	on:click|self={onClose}
>
	<div
		class="flex max-h-[90vh] w-full max-w-md flex-col gap-3 overflow-y-auto rounded-2xl bg-white p-4 text-sm shadow-xl dark:bg-gray-900"
		role="dialog"
		aria-modal="true"
		aria-label={item ? $i18n.t('Edit work item') : $i18n.t('Add work item')}
	>
		<div class="font-medium text-gray-900 dark:text-gray-100">
			{item ? $i18n.t('Edit work item') : $i18n.t('Add work item')}
		</div>
		<label class="flex flex-col gap-1 text-xs text-gray-500">
			{$i18n.t('Name')}
			<input class={input} bind:value={ten} disabled={reportOnly} maxlength="300" />
		</label>
		<label class="flex flex-col gap-1 text-xs text-gray-500">
			{$i18n.t('Work code')}
			<input
				class={input}
				bind:value={ma}
				disabled={reportOnly}
				maxlength="80"
				placeholder={$i18n.t('Leave empty for K9 to give one')}
			/>
		</label>
		<div class="grid grid-cols-2 gap-2 sm:grid-cols-[1fr_1fr_6.5rem]">
			<label class="flex flex-col gap-1 text-xs text-gray-500">
				{$i18n.t('Start date')}
				<input type="date" class={input} bind:value={batDau} max={han || undefined} />
			</label>
			<label class="flex flex-col gap-1 text-xs text-gray-500">
				{$i18n.t('Due date')}
				<input type="date" class={input} bind:value={han} />
			</label>
			<label class="flex flex-col gap-1 text-xs text-gray-500">
				{$i18n.t('Time')}
				<input type="time" class={input} bind:value={hanGio} disabled={!han} />
			</label>
		</div>
		<div class="grid grid-cols-2 gap-2">
			<label class="flex flex-col gap-1 text-xs text-gray-500">
				{$i18n.t('Status')}
				<select class={input} bind:value={trangThai}>
					{#each STATUSES as [value, label]}
						<option {value}>{$i18n.t(label)}</option>
					{/each}
				</select>
			</label>
			<label class="flex flex-col gap-1 text-xs text-gray-500">
				{$i18n.t('Progress (%)')}
				<input type="number" min="0" max="100" class={input} bind:value={tienDo} />
			</label>
		</div>
		{#if !reportOnly && members.length}
			<div class="flex flex-col gap-1 text-xs text-gray-500">
				<div class="flex items-center justify-between">
					<span>{$i18n.t('Owner')}</span>
					{#if ownerIds.length}
						<button type="button" class="text-[0.6875rem] hover:underline" on:click={() => (ownerIds = [])}
							>{$i18n.t('Clear')}</button
						>
					{/if}
				</div>
				{#if unlinked.length && !ownerIds.length}
					<div class="text-[0.6875rem] text-amber-700 dark:text-amber-300">
						{$i18n.t('Read from the messages: {{names}} (not matched to an account)', {
							names: unlinked.join(', ')
						})}
					</div>
				{/if}
				{#if members.length > 6}
					<input
						class={input}
						placeholder={$i18n.t('Search members')}
						bind:value={ownerQuery}
					/>
				{/if}
				<div class="flex max-h-36 flex-col gap-0.5 overflow-y-auto rounded-lg border border-gray-100 p-1 dark:border-gray-800">
					{#each shownMembers as member (member.id)}
						<label class="flex items-center gap-2 rounded-md px-1.5 py-1 hover:bg-gray-50 dark:hover:bg-gray-800">
							<input
								type="checkbox"
								checked={ownerIds.includes(member.id)}
								on:change={(e) =>
									(ownerIds = e.currentTarget.checked
										? [...ownerIds, member.id]
										: ownerIds.filter((i) => i !== member.id))}
							/>
							<span class="text-gray-800 dark:text-gray-200">{member.name}</span>
							{#if member.email}<span class="truncate text-[0.6875rem] text-gray-400">{member.email}</span>{/if}
						</label>
					{/each}
				</div>
			</div>
		{/if}
		<label class="flex flex-col gap-1 text-xs text-gray-500">
			{$i18n.t('Blocker')}
			<textarea class={input} rows="2" bind:value={vuongMac} maxlength="300"></textarea>
		</label>
		<div class="text-[0.6875rem] text-gray-500">
			{$i18n.t(
				'The change is announced in the channel and kept when the progress is read again; a message sent later still updates it.'
			)}
		</div>
		<div class="flex justify-end gap-2">
			<button type="button" class="px-3 py-1.5 text-gray-500" on:click={onClose}>{$i18n.t('Cancel')}</button>
			<button
				type="button"
				class="rounded-lg bg-gray-900 px-3 py-1.5 text-white disabled:opacity-50 dark:bg-white dark:text-gray-900"
				disabled={saving}
				on:click={save}>{$i18n.t('Save')}</button
			>
		</div>
		{#if item}
			<div class="border-t border-gray-100 pt-2 dark:border-gray-800">
				<div class="mb-1 text-xs font-medium text-gray-700 dark:text-gray-300">
					{$i18n.t('Changes by hand')}
				</div>
				{#if history === null}
					<div class="text-xs text-gray-400">…</div>
				{:else if !history.length}
					<div class="text-xs text-gray-400">{$i18n.t('No changes by hand yet')}</div>
				{:else}
					<ul class="flex flex-col gap-1.5">
						{#each history as edit (edit.id)}
							<li class="text-xs">
								<div class="text-gray-800 dark:text-gray-200">{edit.text}</div>
								<div class="text-[0.6875rem] text-gray-500">
									{edit.user_name} · {when(edit.created_at)}{edit.via === 'chat'
										? ` · ${$i18n.t('via the AI assistant')}`
										: ''}
								</div>
							</li>
						{/each}
					</ul>
				{/if}
			</div>
		{/if}
	</div>
</div>
