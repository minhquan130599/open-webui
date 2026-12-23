// How each status of a work item is shown.
// t('Not started') t('In progress') t('Blocked') t('Paused') t('Done')
export const STATUS: Record<string, { label: string; pill: string; color: string }> = {
	chua_bat_dau: {
		label: 'Not started',
		pill: 'bg-gray-100 text-gray-600 dark:bg-gray-800 dark:text-gray-300',
		color: 'bg-gray-400 dark:bg-gray-500'
	},
	dang_lam: {
		label: 'In progress',
		pill: 'bg-blue-50 text-blue-700 dark:bg-blue-950 dark:text-blue-300',
		color: 'bg-blue-500'
	},
	bi_chan: {
		label: 'Blocked',
		pill: 'bg-red-50 text-red-700 dark:bg-red-950 dark:text-red-300',
		color: 'bg-red-500'
	},
	tam_dung: {
		label: 'Paused',
		pill: 'bg-amber-50 text-amber-700 dark:bg-amber-950 dark:text-amber-300',
		color: 'bg-amber-500'
	},
	hoan_thanh: {
		label: 'Done',
		pill: 'bg-green-50 text-green-700 dark:bg-green-950 dark:text-green-300',
		color: 'bg-green-500'
	}
};
