<script lang="ts">
	import { getContext, onMount } from 'svelte';
	import { toast } from 'svelte-sonner';

	import {
		adminRemoveTelegramBot,
		adminUnlinkTelegram,
		getTelegramAccounts,
		getTelegramAdminSettings,
		getTelegramStatus,
		saveTelegramAdminSettings,
		type TelegramAdminAccount
	} from '$lib/apis/telegram';
	import { WEBUI_API_BASE_URL } from '$lib/constants';
	import Switch from '$lib/components/common/Switch.svelte';
	import AdminSettingRow from './AdminSettingRow.svelte';
	import AdminSettingSection from './AdminSettingSection.svelte';

	const i18n: any = getContext('i18n');

	export let saveHandler: () => void = () => {};

	let values: Record<string, any> | null = null;
	let status: Record<string, any> = {};
	let accounts: TelegramAdminAccount[] = [];
	let channels: { id: string; name: string; type?: string }[] = [];
	let channelFilter = '';

	const inputClass =
		'w-full rounded-lg border border-gray-100 bg-transparent px-2.5 py-1.5 text-sm outline-none dark:border-gray-850';

	// What a channel sends back to the user's Telegram (backend: telegram.relay).
	$: relayModes = [
		['knight', $i18n.t('Only the answers of Knight (default)')],
		['mentions', $i18n.t('Messages that mention the user, and the answers of Knight')],
		['all', $i18n.t('Every message of the channel')],
		['off', $i18n.t('Nothing (one way: Telegram to the channel only)')]
	];

	const loadChannels = async () => {
		const res = await fetch(`${WEBUI_API_BASE_URL}/channels/list`, {
			headers: { authorization: `Bearer ${localStorage.token}` }
		}).catch(() => null);
		channels = res?.ok ? (await res.json()).filter((c: any) => c.type !== 'dm') : [];
	};

	onMount(async () => {
		try {
			values = await getTelegramAdminSettings(localStorage.token);
			[status, accounts] = await Promise.all([
				getTelegramStatus(localStorage.token).catch(() => ({})),
				getTelegramAccounts(localStorage.token).catch(() => [])
			]);
			await loadChannels();
		} catch (e: any) {
			toast.error(e?.detail ?? String(e));
		}
	});

	const save = async () => {
		if (!values) return;
		try {
			values = await saveTelegramAdminSettings(localStorage.token, { ...values });
			saveHandler();
		} catch (e: any) {
			toast.error(e?.detail ?? String(e));
		}
	};

	const unlink = async (account: TelegramAdminAccount) => {
		if (!confirm($i18n.t('Unlink the Telegram of {{name}}?', { name: account.user_name || account.user_email }))) return;
		await adminUnlinkTelegram(localStorage.token, account.user_id).catch((e) => toast.error(e?.detail ?? String(e)));
		accounts = accounts.map((a) => (a.user_id === account.user_id ? { ...a, telegram_user_id: '', username: null, display_name: null } : a));
	};

	const removeBot = async (account: TelegramAdminAccount) => {
		if (!confirm($i18n.t('Stop the bot of {{name}}? Its token is deleted and the user has to enter a new one.', { name: account.user_name || account.user_email }))) return;
		await adminRemoveTelegramBot(localStorage.token, account.user_id).catch((e) => toast.error(e?.detail ?? String(e)));
		accounts = accounts.map((a) => (a.user_id === account.user_id ? { ...a, bot: null } : a));
	};

	const toggleBlocked = (id: string) => {
		if (!values) return;
		const list: string[] = values['telegram.blocked_channels'] ?? [];
		values['telegram.blocked_channels'] = list.includes(id) ? list.filter((c) => c !== id) : [...list, id];
	};

	const ago = (seconds?: number) =>
		seconds ? new Date(seconds * 1000).toLocaleString('vi-VN', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' }) : '—';
	const when = (ns: number | null) => (ns ? ago(Math.floor(ns / 1e9)) : '—');

	$: shownChannels = channels.filter((c) => !channelFilter || c.name.toLowerCase().includes(channelFilter.toLowerCase()));
</script>

<form class="flex h-full flex-col justify-between text-sm" on:submit|preventDefault={save}>
	<h2 class="mb-4 text-sm font-medium text-gray-900 dark:text-white">{$i18n.t('settings.admin.telegram.title')}</h2>

	<div class="scrollbar-hover min-h-0 flex-1 overflow-y-auto pr-1.5">
		{#if values}
			<AdminSettingSection title={$i18n.t('Bots')} first>
				<p class="text-xs text-gray-500">
					{$i18n.t('There is no shared bot: each user creates an own bot with @BotFather and enters its token in Settings → Account → Telegram. A bot only answers the Telegram linked to its owner, so a leaked token exposes one person only.')}
				</p>
				<div class="rounded-lg bg-gray-50 p-2.5 text-xs dark:bg-gray-850">
					{$i18n.t('Reading messages')}:
					<span class={status?.reading ? 'text-green-600' : 'text-gray-500'}>{status?.reading ? $i18n.t('yes') : $i18n.t('no')}</span>
					· {$i18n.t('bots')}: {status?.bots ?? 0} · {$i18n.t('last OK')}: {ago(status?.last_ok)}
				</div>
			</AdminSettingSection>

			<AdminSettingSection title={$i18n.t('Features')}>
				<AdminSettingRow
					label={$i18n.t('Chat with channels from Telegram')}
					description={$i18n.t('Users with the "Telegram" permission (Users → Groups → Permissions; admins always) choose a channel in their bot and write into it under their own name. Messages are ordinary chat; Knight answers only when called (@Knight), as on the web.')}
					let:labelId
				>
					<Switch ariaLabelledbyId={labelId} bind:state={values['telegram.ask']} />
				</AdminSettingRow>
				<label class="flex flex-col gap-1 text-xs text-gray-500">
					{$i18n.t('Messages of the channel sent back to Telegram')}
					<select class={inputClass} bind:value={values['telegram.relay']}>
						{#each relayModes as [value, label]}
							<option {value}>{label}</option>
						{/each}
					</select>
				</label>
				<AdminSettingRow
					label={$i18n.t('Scheduled reports by Telegram')}
					description={$i18n.t('A report goes to the Telegram of its owner, through the owner’s own bot.')}
					let:labelId
				>
					<Switch ariaLabelledbyId={labelId} bind:state={values['telegram.reports']} />
				</AdminSettingRow>
				<p class="text-xs text-gray-500">
					{$i18n.t('Linking needs email: pressing Start in the bot emails a 6-digit code to the account, entered on the web. Set up the email sender (monitor page → Reminder email) first.')}
				</p>
			</AdminSettingSection>

			<AdminSettingSection title={$i18n.t('Limits')}>
				<label class="flex flex-col gap-1 text-xs text-gray-500">
					{$i18n.t('Messages per user per minute')}
					<input type="number" min="1" max="120" class={inputClass} bind:value={values['telegram.rate_per_minute']} />
				</label>
				<label class="flex flex-col gap-1 text-xs text-gray-500">
					{$i18n.t('Wait for an answer of Knight at most (minutes)')}
					<input type="number" min="1" max="30" class={inputClass} bind:value={values['telegram.answer_minutes']} />
				</label>
				<label class="flex flex-col gap-1 text-xs text-gray-500">
					{$i18n.t('Longest answer of the AI sent to Telegram (characters)')}
					<input type="number" min="100" max="4000" class={inputClass} bind:value={values['telegram.answer_max_chars']} />
				</label>
				<label class="flex flex-col gap-1 text-xs text-gray-500">
					{$i18n.t('Questions to the AI per account per day from Telegram (0: no limit)')}
					<input type="number" min="0" max="1000" class={inputClass} bind:value={values['telegram.ai_per_day']} />
				</label>
				<label class="flex flex-col gap-1 text-xs text-gray-500">
					{$i18n.t('Delete the chat history with the bots after (hours, 0: never, at most 47)')}
					<input type="number" min="0" max="47" class={inputClass} bind:value={values['telegram.delete_after_hours']} />
				</label>
			</AdminSettingSection>

			<AdminSettingSection title={$i18n.t('Channels that cannot be used from Telegram ({{count}})', { count: (values['telegram.blocked_channels'] ?? []).length })}>
				<input class={inputClass} placeholder={$i18n.t('Search channels')} bind:value={channelFilter} />
				<div class="max-h-48 overflow-y-auto rounded-lg border border-gray-100 p-2 dark:border-gray-850">
					{#each shownChannels as channel (channel.id)}
						<label class="flex items-center gap-2 py-0.5 text-xs">
							<input type="checkbox" checked={(values['telegram.blocked_channels'] ?? []).includes(channel.id)} on:change={() => toggleBlocked(channel.id)} />
							#{channel.name}
						</label>
					{:else}
						<div class="text-xs text-gray-500">{$i18n.t('No channel')}</div>
					{/each}
				</div>
			</AdminSettingSection>

			<AdminSettingSection title={$i18n.t('Own bots and linked Telegram ({{count}})', { count: accounts.length })}>
				<div class="overflow-x-auto rounded-xl border border-gray-100 dark:border-gray-850">
					<table class="w-full min-w-[640px] text-xs">
						<thead class="bg-gray-50 text-left text-gray-500 dark:bg-gray-850">
							<tr>
								<th class="px-2.5 py-2 font-medium">{$i18n.t('User')}</th>
								<th class="px-2.5 py-2 font-medium">{$i18n.t('Bot')}</th>
								<th class="px-2.5 py-2 font-medium">Telegram</th>
								<th class="px-2.5 py-2 font-medium">{$i18n.t('Last used')}</th>
								<th class="px-2.5 py-2 font-medium"></th>
							</tr>
						</thead>
						<tbody>
							{#each accounts as account (account.user_id)}
								<tr class="border-t border-gray-100 dark:border-gray-850">
									<td class="px-2.5 py-2">{account.user_name}<span class="block text-gray-500">{account.user_email}</span></td>
									<td class="px-2.5 py-2">
										{#if account.bot}
											@{account.bot.username || account.bot.bot_id}
											{#if !account.bot.started}<span class="block text-amber-600">{$i18n.t('Start not pressed yet')}</span>{/if}
											{#if account.bot.error}<span class="block text-red-600">{account.bot.error}</span>{/if}
										{:else}
											<span class="text-gray-500">—</span>
										{/if}
									</td>
									<td class="px-2.5 py-2">
										{#if account.telegram_user_id}
											{account.username ? `@${account.username}` : account.display_name}
											<span class="block text-gray-500">{when(account.linked_at)}</span>
										{:else}
											<span class="text-gray-500">{$i18n.t('Not linked')}</span>
										{/if}
									</td>
									<td class="px-2.5 py-2">{when(account.last_seen_at)}</td>
									<td class="px-2.5 py-2 text-right whitespace-nowrap">
										{#if account.telegram_user_id}
											<button type="button" class="px-1 text-red-600" on:click={() => unlink(account)}>{$i18n.t('Unlink')}</button>
										{/if}
										{#if account.bot}
											<button type="button" class="px-1 text-red-600" on:click={() => removeBot(account)}>{$i18n.t('Stop bot')}</button>
										{/if}
									</td>
								</tr>
							{:else}
								<tr><td colspan="5" class="px-2.5 py-3 text-gray-500">{$i18n.t('Nobody has set a bot or linked Telegram yet.')}</td></tr>
							{/each}
						</tbody>
					</table>
				</div>
			</AdminSettingSection>
		{/if}
	</div>
	<div class="flex justify-end pt-6 text-sm font-normal">
		<button
			class="flex h-7 shrink-0 items-center justify-center gap-1.5 rounded-lg bg-gray-900 px-2.5 text-xs font-normal text-white transition hover:bg-black disabled:opacity-60 dark:bg-gray-100 dark:text-gray-900 dark:hover:bg-white"
			type="submit"
		>
			{$i18n.t('Save')}
		</button>
	</div>
</form>
