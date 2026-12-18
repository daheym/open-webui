import type { i18n } from 'i18next';

// Keep fork-only labels independent of the generated upstream catalogs.
// Administrators can override individual retention.* translations as usual.
const english = {
	catch_up: 'Run once after a missed schedule',
	chat_lock: 'Protect',
	chat_unlock: 'Unprotect',
	chat_lock_hint:
		'Keep this chat and its files during retention cleanup. You can still delete them manually.',
	chat_unlock_hint: 'Apply the usual retention rules to this chat and its files again.',
	chat_locked: 'This chat and its files are protected from retention cleanup.',
	chat_unlocked: 'Protection removed. The usual retention rules apply.',
	chat_lock_error: 'Could not change protection. Reopen the chat menu to check its status.',
	chat_lock_unavailable: 'Chat protection unavailable',
	cleanup_files: 'Clean up exclusive attachments',
	confirm: 'Confirm permanent deletion',
	days: 'Retention period in days',
	deleted_chats: 'Chats deleted',
	deleted_files: 'Files removed',
	deleted_vectors: 'Vector entries removed',
	description:
		'Inactivity starts at the last chat or message update. Reading a chat does not reset the clock. Linked knowledge documents are always preserved. Times below use your browser’s timezone.',
	dry_run: 'Dry-run mode',
	forced: 'This deployment only allows dry runs. No chats or files will be deleted.',
	duration_ms: 'Duration (ms)',
	eligible_chats: 'Eligible chats in batch',
	eligible_files: 'Eligible files',
	eligible_vectors: 'Eligible vector entries',
	enabled: 'Automatic retention',
	errors: 'Recent errors',
	error: 'Unable to complete the retention request. Check the job status and refresh.',
	estimated_bytes: 'Estimated reclaimable bytes',
	expired: 'Expired chats',
	history: 'Cleanup history',
	include_archived: 'Include archived chats',
	invalid: 'Check the retention period, time and IANA timezone.',
	knowledge: 'Knowledge files protected',
	last_attempt: 'Last attempt',
	last_success: 'Last successful run',
	locked: 'Chats protected by a lock',
	next_run: 'Next scheduled run',
	outstanding: 'Pending files / retries exhausted',
	pin_hint:
		'A chat’s lock always protects it and its files from cleanup, even when this option is off.',
	pinned: 'Chats protected by pinning',
	preview: 'Preview cleanup',
	protect_knowledge: 'Also protect files with historical knowledge metadata',
	protect_pinned: 'Protect pinned chats',
	reclaimed_bytes: 'Local bytes reclaimed',
	retries: 'Retries',
	run: 'Execute cleanup now',
	scanned: 'Chats scanned',
	shared: 'Shared files protected',
	skipped: 'Skipped',
	status: 'Latest job status',
	test: 'Run dry-run now',
	throttle: 'Wait 10 seconds between runs.',
	time: 'Daily execution time',
	title: 'Data retention policy',
	warnRun:
		'Permanently delete eligible conversations and clean up resources according to the saved policy now?',
	warnSave:
		'Saving with dry-run disabled allows automatic permanent deletion. Verify the policy and your backups before continuing.',
	zone: 'IANA timezone'
};
type Label = keyof typeof english;

const german: Record<Label, string> = {
	catch_up: 'Verpassten Lauf einmal nachholen',
	chat_lock: 'Schützen',
	chat_unlock: 'Schutz aufheben',
	chat_lock_hint:
		'Diesen Chat und seine Dateien bei der Bereinigung behalten. Du kannst sie weiterhin manuell löschen.',
	chat_unlock_hint:
		'Für diesen Chat und seine Dateien wieder die üblichen Aufbewahrungsregeln anwenden.',
	chat_locked: 'Dieser Chat und seine Dateien sind vor der Bereinigung geschützt.',
	chat_unlocked: 'Schutz aufgehoben. Die üblichen Aufbewahrungsregeln gelten wieder.',
	chat_lock_error:
		'Schutz konnte nicht geändert werden. Öffne das Chatmenü erneut, um den Status zu prüfen.',
	chat_lock_unavailable: 'Chatschutz nicht verfügbar',
	cleanup_files: 'Exklusive Anhänge löschen',
	confirm: 'Endgültiges Löschen bestätigen',
	days: 'Aufbewahrungsfrist in Tagen',
	deleted_chats: 'Gelöschte Chats',
	deleted_files: 'Gelöschte Dateien',
	deleted_vectors: 'Gelöschte Vektoreinträge',
	description:
		'Die Frist beginnt mit der letzten Änderung am Chat oder an einer Nachricht. Lesen setzt die Frist nicht zurück. Verknüpfte Wissensdokumente bleiben immer erhalten. Zeitangaben im Bericht gelten in der Zeitzone des Browsers.',
	dry_run: 'Testmodus',
	forced: 'Diese Installation erlaubt nur Testläufe. Es werden keine Chats oder Dateien gelöscht.',
	duration_ms: 'Dauer (ms)',
	eligible_chats: 'Fällige Chats im Lauf',
	eligible_files: 'Fällige Dateien',
	eligible_vectors: 'Fällige Vektoreinträge',
	enabled: 'Automatische Bereinigung',
	errors: 'Letzte Fehler',
	error: 'Anfrage fehlgeschlagen. Prüfe den Status und aktualisiere die Ansicht.',
	estimated_bytes: 'Geschätzt freigebbare Bytes',
	expired: 'Abgelaufene Chats',
	history: 'Verlauf der Bereinigung',
	include_archived: 'Archivierte Chats einbeziehen',
	invalid: 'Prüfe Frist, Uhrzeit und IANA-Zeitzone.',
	knowledge: 'Geschützte Wissensdateien',
	last_attempt: 'Letzter Versuch',
	last_success: 'Letzter erfolgreicher Lauf',
	locked: 'Durch ein Schloss geschützte Chats',
	next_run: 'Nächster geplanter Lauf',
	outstanding: 'Ausstehende Dateien / Versuche erschöpft',
	pin_hint:
		'Das Schloss schützt den Chat und seine Dateien auch dann vor der Bereinigung, wenn diese Option deaktiviert ist.',
	pinned: 'Durch Anheften geschützte Chats',
	preview: 'Vorschau',
	protect_knowledge: 'Auch Dateien mit früherem Wissensbezug schützen',
	protect_pinned: 'Angeheftete Chats schützen',
	reclaimed_bytes: 'Lokal freigegebene Bytes',
	retries: 'Wiederholungen',
	run: 'Jetzt bereinigen',
	scanned: 'Geprüfte Chats',
	shared: 'Geschützte geteilte Dateien',
	skipped: 'Übersprungen',
	status: 'Letzter Auftragsstatus',
	test: 'Testlauf starten',
	throttle: 'Warte zwischen Läufen 10 Sekunden.',
	time: 'Tägliche Ausführungszeit',
	title: 'Richtlinie zur Datenaufbewahrung',
	warnRun:
		'Fällige Chats jetzt endgültig löschen und Ressourcen gemäß der gespeicherten Richtlinie bereinigen?',
	warnSave:
		'Bei deaktiviertem Testmodus kann die automatische Bereinigung Daten endgültig löschen. Prüfe vorher die Richtlinie und die Sicherungen.',
	zone: 'IANA-Zeitzone'
};

export function retentionLabel(i18n: i18n, key: Label): string {
	const language = i18n.language?.split('-')[0];
	const name = 'retention.' + key;
	return i18n.t(name, { defaultValue: (language === 'de' ? german : english)[key] });
}
