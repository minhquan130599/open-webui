import type { WorkCode } from '$lib/apis/tracker';

// "1h30", "45p", "0": minutes as people read them.
export const duration = (minutes: number): string => {
	const hours = Math.floor(minutes / 60);
	const rest = minutes % 60;
	if (!hours) return rest ? `${rest}p` : '0';
	return rest ? `${hours}h${String(rest).padStart(2, '0')}` : `${hours}h`;
};

// "1 giờ 30 phút": the same, written out in the page's language.
export const longDuration = (minutes: number, translate: (key: string, values: object) => string) => {
	const values = { hours: Math.floor(minutes / 60), minutes: minutes % 60 };
	if (!values.hours) return translate('{{minutes}} min', values);
	return translate(values.minutes ? '{{hours}} hr {{minutes}} min' : '{{hours}} hr', values);
};

const pad = (n: number) => String(n).padStart(2, '0');

// Days as YYYY-MM-DD, counted in UTC so no time zone or clock change moves them.
export const addDays = (day: string, count: number): string => {
	const [y, m, d] = day.split('-').map(Number);
	const date = new Date(Date.UTC(y, m - 1, d + count));
	return `${date.getUTCFullYear()}-${pad(date.getUTCMonth() + 1)}-${pad(date.getUTCDate())}`;
};

export const mondayOf = (day: string): string => {
	const [y, m, d] = day.split('-').map(Number);
	return addDays(day, -((new Date(Date.UTC(y, m - 1, d)).getUTCDay() + 6) % 7));
};

export const weekOf = (monday: string): string[] => [0, 1, 2, 3, 4, 5, 6].map((n) => addDays(monday, n));

export const shortDay = (day: string): string => `${day.slice(8)}/${day.slice(5, 7)}`;

// "20/11", with the year when it is not the year of `today`; '' without a day.
export const dayOf = (day: string | null | undefined, today: string): string =>
	day ? shortDay(day) + (day.slice(0, 4) === today.slice(0, 4) ? '' : `/${day.slice(0, 4)}`) : '';

// Work time can be recorded on: not cancelled, not deleted, not a code still looking for its work.
export const canLog = (code: WorkCode): boolean => ['mo', 'cho_duyet', 'dong'].includes(code.tinh_trang);
