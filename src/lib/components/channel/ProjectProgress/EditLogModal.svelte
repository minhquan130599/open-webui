<script lang="ts">
	// The channel's changes by hand (progress panel, AI assistant), newest first, and — for the owner and admins —
	// who may make them and whether they are announced in the channel.
	import { getContext, onMount } from 'svelte';
	import { toast } from 'svelte-sonner';

	import {
		getChannelTeam,
		getTrackerEdits,
		setTrackerEditSettings,
		type EditLevel,
		type TrackerEdit
	} from '$lib/apis/tracker';

	const i18n = getContext<any>('i18n');

	export let channelId: string;
	export let onClose: () => void = () => {};
	export let onChanged: () => void = () => {};

	const LEVELS: [EditLevel | '', string][] = [
		['', 'System default'],
		['admin', 'Admins only'],
		['quan_ly', 'Admins, owner and managers'],
		['thanh_vien', 'Every member (their own work)'],
		['moi_nguoi', 'Every member (full rights)']
	];

	let edits: TrackerEdit[] | null = null;
	let settings: {
		quyen_sua: EditLevel | null;
		thong_bao_sua: boolean;
		edit_level: EditLevel;
		can_set_level: boolean;
		can_set_notices: boolean;
	} | null = null;
	let level: EditLevel | '' = '';
	let saving = false;

	onMount(async () => {
		const [log, team] = await Promise.all([
			getTrackerEdits(localStorage.token, channelId).catch(() => []),
			getChannelTeam(localStorage.token, channelId).catch(() => null)
		]);
		edits = log;
		settings = (team as any)?.edit_settings ?? null;
		level = settings?.quyen_sua ?? '';
	});

	const save = async (change: { quyen_sua?: EditLevel | null; thong_bao_sua?: boolean }) => {
		saving = true;
		try {
			const result = await setTrackerEditSettings(localStorage.token, channelId, change);
			settings = settings ? { ...settings, ...result } : settings;
			toast.success($i18n.t('Saved'));
			onChanged();
		} catch (error: any) {
			toast.error(`${error?.detail ?? error}`);
			level = settings?.quyen_sua ?? '';
		} finally {
			saving = false;
		}
	};

	const when = (ns: number) => new Date(ns / 1e6).toLocaleString('vi-VN');
</script>

<div
	class="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4"
	role="presentation"
	on:click|self={onClose}
>
	<div
		class="flex max-h-[90vh] w-full max-w-lg flex-col gap-3 overflow-y-auto rounded-2xl bg-white p-4 text-sm shadow-xl dark:bg-gray-900"
		role="dialog"
		aria-modal="true"
		aria-label={$i18n.t('Changes by hand')}
	>
		<div class="flex items-center justify-between">
			<div class="font-medium text-gray-900 dark:text-gray-100">{$i18n.t('Changes by hand')}</div>
			<button type="button" class="text-xs text-gray-500" on:click={onClose}>{$i18n.t('Close')}</button>
		</div>

		{#if settings && (settings.can_set_level || settings.can_set_notices)}
			<div class="flex flex-col gap-2 rounded-xl bg-gray-50 p-3 text-xs dark:bg-gray-850">
				{#if settings.can_set_level}
					<label class="flex items-center justify-between gap-2">
						<span class="text-gray-700 dark:text-gray-300">{$i18n.t('Who may change the progress')}</span>
						<select
							class="rounded-lg border border-gray-200 bg-transparent px-2 py-1 dark:border-gray-700"
							bind:value={level}
							disabled={saving}
							on:change={() => save({ quyen_sua: level || null })}
						>
							{#each LEVELS as [value, label]}
								<option {value}>{$i18n.t(label)}</option>
							{/each}
						</select>
					</label>
				{/if}
				{#if settings.can_set_notices}
					<label class="flex items-center justify-between gap-2">
						<span class="text-gray-700 dark:text-gray-300">{$i18n.t('Announce changes in the channel')}</span>
						<input
							type="checkbox"
							checked={settings.thong_bao_sua}
							disabled={saving}
							on:change={(e) => save({ thong_bao_sua: e.currentTarget.checked })}
						/>
					</label>
				{/if}
			</div>
		{/if}

		{#if edits === null}
			<div class="text-xs text-gray-400">…</div>
		{:else if !edits.length}
			<div class="text-xs text-gray-400">{$i18n.t('No changes by hand yet')}</div>
		{:else}
			<ul class="flex flex-col gap-2">
				{#each edits as edit (edit.id)}
					<li class="text-xs">
						<div class="text-gray-800 dark:text-gray-200">{edit.text}</div>
						<div class="text-[0.6875rem] text-gray-500">
							{edit.via === 'chat'
								? $i18n.t('AI assistant, asked by {{name}}', { name: edit.user_name })
								: edit.user_name} · {when(edit.created_at)}{edit.via === 'chat'
								? ` · ${edit.yeu_cau?.kenh ? $i18n.t('in the channel') : $i18n.t('private chat')}${(edit.yeu_cau?.tep ?? []).length ? ` · ${(edit.yeu_cau?.tep ?? []).join(', ')}` : ''}`
								: ''}
						</div>
					</li>
				{/each}
			</ul>
		{/if}
	</div>
</div>
