import { createInstance } from 'i18next';
import { describe, it, expect } from 'vitest';
import { retentionLabel } from './retention';

describe('retention translations', () => {
	it.each([
		['en-US', 'Retention period in days'],
		['de-DE', 'Richtlinie zur Datenaufbewahrung'],
		['fr-FR', 'Retention period in days']
	])('renders a label for %s', async (lng, expected) => {
		const i18n = createInstance();
		await i18n.init({ lng, resources: {}, keySeparator: false });
		expect(retentionLabel(i18n, lng === 'de-DE' ? 'title' : 'days')).toBe(expected);
	});

	it.each([
		['en-US', 'Protect', 'Unprotect', 'files'],
		['de-DE', 'Schützen', 'Schutz aufheben', 'Dateien'],
		['fr-FR', 'Protect', 'Unprotect', 'files']
	])('explains chat and attachment protection in %s', async (lng, protect, unprotect, files) => {
		const i18n = createInstance();
		await i18n.init({ lng, resources: {}, keySeparator: false });
		expect(retentionLabel(i18n, 'chat_lock')).toBe(protect);
		expect(retentionLabel(i18n, 'chat_unlock')).toBe(unprotect);
		expect(retentionLabel(i18n, 'chat_lock_hint')).toContain(files);
		expect(retentionLabel(i18n, 'chat_locked')).toContain(files);
	});

	it('honors administrator overrides', async () => {
		const i18n = createInstance();
		await i18n.init({
			lng: 'en-US',
			resources: { 'en-US': { translation: { 'retention.title': 'Custom policy' } } },
			keySeparator: false
		});
		expect(retentionLabel(i18n, 'title')).toBe('Custom policy');
	});
});
