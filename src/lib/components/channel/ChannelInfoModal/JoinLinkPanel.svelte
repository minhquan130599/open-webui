<script lang="ts">
	// "Chia sẻ kênh": the channel's join link (copy, make a new one, turn it off) and the requests to join waiting for
	// a decision. Shown to the owner, the managers and admins.
	import { getContext, onMount } from 'svelte';
	import { toast } from 'svelte-sonner';

	import {
		decideJoinRequest,
		getJoinLink,
		getJoinRequests,
		joinLinkUrl,
		newJoinLink,
		turnOffJoinLink,
		type JoinRequest
	} from '$lib/apis/channels';
	import { copyToClipboard } from '$lib/utils';

	const i18n = getContext<any>('i18n');

	export let channelId: string;
	export let onMembersChanged: () => void = () => {};

	let link: string | null = null;
	let requests: JoinRequest[] = [];
	let busy = false;

	const load = async () => {
		try {
			const [current, waiting] = await Promise.all([
				getJoinLink(localStorage.token, channelId),
				getJoinRequests(localStorage.token, channelId)
			]);
			link = current.token ? (current.url ?? joinLinkUrl(current.token)) : null;
			requests = waiting;
		} catch (e) {
			console.error(e);
		}
	};

	const run = async (action: () => Promise<void>) => {
		busy = true;
		try {
			await action();
		} catch (e: any) {
			toast.error(`${e}`);
		} finally {
			busy = false;
		}
	};

	const makeLink = () =>
		run(async () => {
			const made = await newJoinLink(localStorage.token, channelId);
			link = made.url ?? joinLinkUrl(made.token);
			await copy();
		});

	const turnOff = () =>
		run(async () => {
			await turnOffJoinLink(localStorage.token, channelId);
			link = null;
			toast.success($i18n.t('Join link turned off'));
		});

	const copy = async () => {
		if (link && (await copyToClipboard(link))) toast.success($i18n.t('Join link copied'));
	};

	const decide = (request: JoinRequest, approve: boolean) =>
		run(async () => {
			await decideJoinRequest(localStorage.token, channelId, request.user_id, approve);
			requests = requests.filter((r) => r.user_id !== request.user_id);
			toast.success(approve ? $i18n.t('{{name}} joined the channel', { name: request.name }) : $i18n.t('Request rejected'));
			if (approve) onMembersChanged();
		});

	onMount(load);
</script>

<div class="mx-1 mb-2 flex flex-col gap-2 rounded-xl bg-gray-50 p-2.5 text-xs dark:bg-gray-850">
	<div class="flex items-center justify-between">
		<span class="font-medium text-gray-700 dark:text-gray-300">{$i18n.t('Share channel')}</span>
		<div class="flex gap-2">
			{#if link}
				<button type="button" class="text-gray-500 hover:underline disabled:opacity-50" disabled={busy} on:click={turnOff}
					>{$i18n.t('Turn off')}</button
				>
			{/if}
			<button type="button" class="text-gray-700 hover:underline disabled:opacity-50 dark:text-gray-200" disabled={busy} on:click={makeLink}
				>{link ? $i18n.t('New link') : $i18n.t('Create join link')}</button
			>
		</div>
	</div>
	{#if link}
		<button
			type="button"
			class="truncate rounded-lg border border-gray-200 bg-white px-2 py-1 text-left text-gray-600 dark:border-gray-700 dark:bg-gray-900 dark:text-gray-300"
			title={$i18n.t('Copy')}
			on:click={copy}>{link}</button
		>
		<div class="text-[0.6875rem] text-gray-500">
			{$i18n.t('People who open the link ask to join; the owner, managers and admins approve them here.')}
		</div>
	{/if}
	{#if requests.length}
		<div class="font-medium text-gray-700 dark:text-gray-300">
			{$i18n.t('Requests to join ({{count}})', { count: requests.length })}
		</div>
		{#each requests as request (request.user_id)}
			<div class="flex items-center justify-between gap-2">
				<div class="min-w-0">
					<div class="truncate text-gray-800 dark:text-gray-200">{request.name}</div>
					{#if request.note}<div class="truncate text-[0.6875rem] text-gray-500">{request.note}</div>{/if}
				</div>
				<div class="flex shrink-0 gap-1">
					<button
						type="button"
						class="rounded-md bg-gray-900 px-2 py-0.5 text-white disabled:opacity-50 dark:bg-white dark:text-gray-900"
						disabled={busy}
						on:click={() => decide(request, true)}>{$i18n.t('Approve')}</button
					>
					<button
						type="button"
						class="rounded-md px-2 py-0.5 text-gray-500 hover:bg-gray-100 disabled:opacity-50 dark:hover:bg-gray-800"
						disabled={busy}
						on:click={() => decide(request, false)}>{$i18n.t('Reject')}</button
					>
				</div>
			</div>
		{/each}
	{/if}
</div>
