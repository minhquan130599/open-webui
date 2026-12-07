<script lang="ts">
	// A channel's join link: shows the channel and lets the person ask to join; the owner, managers and admins
	// decide. A member goes straight to the channel.
	import { getContext, onMount } from 'svelte';
	import { goto } from '$app/navigation';
	import { page } from '$app/stores';
	import { toast } from 'svelte-sonner';

	import { getJoinPage, requestToJoin, type JoinPage } from '$lib/apis/channels';
	import Spinner from '$lib/components/common/Spinner.svelte';

	const i18n = getContext<any>('i18n');

	let info: JoinPage | null = null;
	let error = '';
	let note = '';
	let sending = false;

	const load = async () => {
		try {
			info = await getJoinPage(localStorage.token, $page.params.token);
			if (info.status === 'member') goto(`/channels/${info.channel.id}`);
		} catch (e: any) {
			error = `${e}`;
		}
	};

	const ask = async () => {
		sending = true;
		try {
			const result = await requestToJoin(localStorage.token, $page.params.token, note);
			if (result.status === 'member') {
				goto(`/channels/${result.channel_id}`);
				return;
			}
			if (info) info = { ...info, status: 'pending' };
			toast.success($i18n.t('Request sent; you will be told when it is decided'));
		} catch (e: any) {
			toast.error(`${e}`);
		} finally {
			sending = false;
		}
	};

	onMount(load);
</script>

<div class="flex h-full w-full items-center justify-center p-4">
	<div class="flex w-full max-w-sm flex-col gap-3 rounded-2xl border border-gray-100 p-5 text-sm dark:border-gray-800">
		{#if error}
			<div class="text-gray-700 dark:text-gray-300">{error}</div>
			<button type="button" class="self-start text-xs text-gray-500 underline" on:click={() => goto('/')}
				>{$i18n.t('Back to home')}</button
			>
		{:else if !info}
			<Spinner className="size-5" />
		{:else}
			<div class="text-xs text-gray-500">{$i18n.t('You are invited to join the channel')}</div>
			<div class="text-lg font-medium text-gray-900 dark:text-gray-100"># {info.channel.name}</div>
			{#if info.channel.description}
				<div class="whitespace-pre-wrap text-xs text-gray-600 dark:text-gray-400">{info.channel.description}</div>
			{/if}
			{#if info.status === 'pending'}
				<div class="rounded-lg bg-amber-50 px-3 py-2 text-xs text-amber-800 dark:bg-amber-950/40 dark:text-amber-200">
					{$i18n.t('Your request is waiting for the channel owner or a manager to approve it.')}
				</div>
			{:else}
				<textarea
					class="w-full rounded-lg border border-gray-200 bg-transparent px-2 py-1.5 text-sm dark:border-gray-700"
					rows="2"
					maxlength="300"
					placeholder={$i18n.t('A note to the channel managers (optional)')}
					bind:value={note}
				></textarea>
				<button
					type="button"
					class="rounded-lg bg-gray-900 px-3 py-2 text-white disabled:opacity-50 dark:bg-white dark:text-gray-900"
					disabled={sending}
					on:click={ask}>{$i18n.t('Ask to join')}</button
				>
			{/if}
		{/if}
	</div>
</div>
