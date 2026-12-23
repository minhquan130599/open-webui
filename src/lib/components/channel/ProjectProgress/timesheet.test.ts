import { describe, expect, it } from 'vitest';

import { addDays, duration, mondayOf, weekOf } from './timesheet';

describe('timesheet helpers', () => {
	it('writes minutes as hours and minutes', () => {
		expect([0, 45, 60, 65, 90, 1440].map(duration)).toEqual(['0', '45p', '1h', '1h05', '1h30', '24h']);
	});

	it('finds the week of a day, across months and years', () => {
		expect(mondayOf('2026-12-23')).toBe('2026-12-21');
		expect(mondayOf('2026-12-21')).toBe('2026-12-21');
		expect(mondayOf('2027-01-03')).toBe('2026-12-28'); // a Sunday
		expect(weekOf('2026-12-28')[6]).toBe('2027-01-03');
		expect(addDays('2028-02-28', 1)).toBe('2028-02-29');
	});
});
