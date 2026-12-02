<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18n } from 'i18next';
	const i18n = getContext<Writable<I18n>>('i18n');
</script>

<span
	class="inline-flex shrink-0 items-center gap-1 whitespace-nowrap text-[0.6875rem] font-normal leading-4 text-gray-500 dark:text-gray-400"
	title={$i18n.t('This message was sent from Telegram')}
	aria-label={$i18n.t('Sent from Telegram')}
>
	<svg
		aria-hidden="true"
		viewBox="0 0 24 24"
		fill="currentColor"
		class="size-3 text-sky-600 dark:text-sky-400"
	>
		<path
			d="M21.4 3.2 2.9 10.3c-1.3.5-1.3 1.2-.2 1.5l4.7 1.5 1.8 5.5c.2.6.1.8.8.8.5 0 .7-.2 1-.5l2.3-2.2 4.8 3.5c.9.5 1.5.3 1.7-.8l3.1-14.6c.3-1.3-.5-1.9-1.5-1.3ZM9.2 13l9.2-5.8c.5-.3.9-.1.6.2l-7.6 6.9-.3 3.4L9.2 13Z"
		/>
	</svg>
	Telegram
</span>
