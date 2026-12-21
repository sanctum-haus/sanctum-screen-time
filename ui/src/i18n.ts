/*
 * i18n — fr-CA default, EN toggle. EVERY UI string goes through t()
 * (plan Global Constraints: no hardcoded UI copy).
 *
 * The French dictionary is the source of truth for the key set; the English
 * dictionary is typed against it, so a missing translation is a compile
 * error — no silent fallbacks, no drift.
 */

import { useSyncExternalStore } from 'react';

export type Locale = 'fr-CA' | 'en';

export const LOCALE_STORAGE_KEY = 'sanctum.screen.locale';
const DEFAULT_LOCALE: Locale = 'fr-CA';

// ── Dictionaries ────────────────────────────────────────────────

const fr = {
  'app.title': "Temps d'écran",
  'app.tagline': 'La maison, sous contrôle.',

  'nav.home': 'Accueil',
  'nav.devices': 'Appareils',
  'nav.schedule': 'Horaire',
  'nav.activity': 'Activité',
  'nav.settings': 'Réglages',

  'common.loading': 'Chargement…',
  'common.retry': 'Réessayer',
  'common.cancel': 'Annuler',
  'common.confirm': 'Confirmer',
  'common.close': 'Fermer',

  // Honest error copy — one line per transport classification.
  'error.auth': "Accès refusé — le jeton n'est plus valide. Refais le jumelage dans Réglages.",
  'error.network': 'Impossible de joindre le serveur. Vérifie que tu es sur le réseau de la maison.',
  'error.server': "Le serveur a renvoyé une erreur. Rien n'a été modifié.",
  'error.partial': "Ça n'a pas fonctionné partout — certains appareils n'ont pas répondu.",
  'error.failuresTitle': 'Appareils en échec ({count})',

  // Home — the mom screen.
  'home.pause.button': 'Pause internet',
  'home.pause.sheetTitle': 'Pause internet',
  'home.pause.who': 'Pour qui?',
  'home.pause.allKids': 'Tous les enfants',
  'home.pause.duration': 'Pour combien de temps?',
  'home.pause.dinner': 'Souper 1 h',
  'home.pause.untilWake': "Jusqu'au réveil",
  'home.pause.custom': 'Personnalisé',
  'home.pause.customMinutes': 'Durée (minutes)',
  'home.pause.durationHint': 'Choisis une durée pour continuer.',
  'home.pause.confirm': 'Mettre en pause',

  'kid.status.ok': 'Actif',
  'kid.status.warn': 'Ralenti',
  'kid.status.bad': 'Bloqué',
  'kid.curfewIn': 'Couvre-feu dans {time}',
  'kid.curfewAt': 'Couvre-feu à {time}',
  'kid.noCurfew': "Pas de couvre-feu aujourd'hui",
  'kid.pausedUntil': "En pause jusqu'à {time}",
  'kid.pausedUntilWake': "En pause jusqu'au réveil",
  'kid.curfewActive': 'Couvre-feu — de retour à {time}',
  'kid.curfewActiveNoWake': 'Couvre-feu en cours',
  'kid.bonusUntil': "Temps bonus jusqu'à {time}",
  'kid.winddown': 'Ralenti avant le dodo — couvre-feu à {time}',
  'kid.homeworkUntil': "Devoirs jusqu'à {time}",
  'kid.budget.label': "Budget d'écran",
  'kid.budget.remaining': "Il reste {duration} aujourd'hui",
  'kid.budget.exhausted': "Plus de temps d'écran aujourd'hui",

  'quick.aria': 'Actions rapides pour {name}',
  'quick.plus15': '+15 min',
  'quick.plus30': '+30 min',
  'quick.homework': 'Devoirs',
  'quick.bedtime': 'Dodo maintenant',

  // Devices — per-screen rows: hold, rungs, block/unblock, slow lane.
  'devices.screens': 'Écrans',
  'devices.shared': 'Appareils partagés',
  'devices.kids': 'Appareils des enfants',
  'devices.block': 'Bloquer',
  'devices.unblock': 'Débloquer',
  'devices.overrideUntil': "Débloqué jusqu'à {time}",
  'devices.until': "Jusqu'à…",
  'devices.untilTitle': 'Garder {name} ouvert',
  'devices.untilConfirm': 'Garder ouvert',
  'devices.untilPresets': 'Ce soir',
  'devices.untilClock': 'Ou choisir une heure',
  'playtime.unconfigured': '{service} · pas connecté',
  'playtime.remaining': '{service} · {time} restantes',
  'playtime.open': '{service} · ouvert',
  'playtime.locked': '{service} · bloqué · {reason}',
  'playtime.unclear': '{service} · {reason}',
  'playtime.reason.zero_limit': 'limite à zéro',
  'playtime.reason.outside_window': 'hors des heures',
  'playtime.reason.limit_reached': 'temps écoulé',
  'playtime.reason.limit_reached_logout': 'temps écoulé',
  'playtime.reason.limit_reached_alarm': 'alarme seulement',
  'playtime.reason.limit_reached_notify_only': 'avertissement seulement',
  'playtime.reason.unrestricted': 'sans limite',
  'playtime.reason.within_limit': 'dans la limite',
  'playtime.reason.no_credentials': 'pas connecté',
  'playtime.reason.multiple_children': 'plusieurs enfants',
  'playtime.reason.multiple_devices': 'plusieurs consoles',
  'playtime.reason.platform_locked': 'verrou parental',
  'playtime.reason.read_failed': 'lecture impossible',
  'playtime.reason.unknown': 'état inconnu',

  // HoldBadge — «Bloqué manuellement par papa · expire à 10 h 00».
  'hold.manual': 'Bloqué manuellement par {by}',
  'hold.pause': 'Mis en pause par {by}',
  'hold.homework': 'Bloqué pour les devoirs par {by}',
  'hold.curfew': 'Bloqué — couvre-feu',
  'hold.generic': 'Bloqué par {by}',
  'hold.expiresAt': 'expire à {time}',
  'hold.untilWake': 'expire au réveil',

  // Rung coverage badges — réseau ✓ / miroir ⚠︎ périmé / agent —.
  'rung.network': 'réseau',
  'rung.mirror': 'miroir',
  'rung.agent': 'agent',
  'rung.stale': 'périmé',
  'rung.state.ok': 'actif',
  'rung.state.stale': 'périmé',
  'rung.state.missing': 'absent',
  'rung.state.unknown': 'inconnu',

  // Slow lane (spec §P5) — throttle, never a block.
  'slowlane.action': 'Ralentir',
  'slowlane.sheetTitle': 'Voie lente — {name}',
  'slowlane.speed': 'Quelle vitesse?',
  'slowlane.mbit': '{mbit} Mbit/s',
  'slowlane.duration': 'Pour combien de temps?',
  'slowlane.d30': '30 min',
  'slowlane.d60': '1 h',
  'slowlane.d120': '2 h',
  'slowlane.confirm': 'Ralentir',
  'slowlane.active': "Ralenti à {mbit} Mbit/s · jusqu'à {time}",
  'slowlane.lift': 'Rétablir la vitesse',
  'slowlane.hint': 'Choisis une durée pour continuer.',

  // Schedule — the standing week.
  'schedule.intro': "Aujourd'hui — {date}",
  'schedule.holiday': 'Congé — {name}',
  'schedule.layer.weekday': 'Semaine',
  'schedule.layer.friday': 'Vendredi',
  'schedule.layer.saturday': 'Samedi',
  'schedule.layer.sunday': 'Dimanche',
  'schedule.layer.weekend': 'Fin de semaine',
  'schedule.layer.holiday': 'Congés',
  'schedule.layer.study_mode': 'Études',
  'schedule.hint.weekday': 'Lundi au jeudi.',
  'schedule.hint.weekend': "Seulement si vendredi, samedi ou dimanche n'est pas défini.",
  'schedule.hint.holiday': 'Les soirs de congé, à la place du jour.',
  'schedule.hint.study_mode': "Passe devant les autres jours tant que c'est activé.",
  'schedule.studyOn': 'Activé',
  'schedule.studyUntil': "Activé jusqu'au {date}",
  'schedule.studyExpired': 'La date est passée.',
  'schedule.effectiveNow': 'En vigueur',
  'schedule.times': 'Couvre-feu {curfew} · réveil {wake}',
  'schedule.notSet': 'Pas défini',
  'schedule.edit': 'Modifier',
  'schedule.editTitle': '{name} — {layer}',
  'schedule.curfew': 'Couvre-feu',
  'schedule.wake': 'Réveil',
  'schedule.save': 'Enregistrer',
  'schedule.fillHint': 'Choisis le couvre-feu et le réveil pour continuer.',

  // Activity — by-group bars + budget view.
  'activity.sectionGroups': 'Par catégorie',
  'activity.groups.entertainment': 'Divertissement',
  'activity.groups.games': 'Jeux',
  'activity.groups.gaming': 'Jeux',
  'activity.groups.educational': 'Éducatif',
  'activity.groups.social': 'Réseaux sociaux',
  'activity.groups.streaming': 'Vidéo',
  'activity.groups.video_streaming': 'Vidéo',
  'activity.used': '{used} / {cap}',
  'activity.usedNoCap': '{used} · sans limite',
  'activity.credits': 'Crédits en banque — {duration}',
  'activity.earned': "Gagné aujourd'hui — éducatif {edu} min · marche {steps} min",
  'activity.noBudget': 'Pas de budget configuré — le temps est suivi, pas limité.',

  // Settings — connexion, jumelage, miroirs, journal (plan Task 5).
  'settings.connection.title': 'Connexion',
  'settings.connection.ok': 'Connecté au serveur',
  'settings.connection.checkedAt': 'vérifié à {time}',
  'settings.connection.down': 'Serveur injoignable',

  'settings.pairing.title': 'Accès téléphone',
  'settings.pairing.staged': "En attente d'activation",
  'settings.pairing.stagedHint':
    "Pour l'instant, le serveur est accessible seulement depuis cet ordinateur. " +
    "Dès que l'accès à distance sera activé, le code de jumelage va apparaître ici.",
  'settings.pairing.scan':
    "Scanne ce code avec la caméra du téléphone : l'application va s'ouvrir déjà connectée.",
  'settings.pairing.qrAlt': 'Code QR de jumelage',
  'settings.pairing.noToken':
    "Aucun jeton d'accès enregistré sur cet appareil — impossible de créer le code de jumelage.",

  'settings.mirrors.title': "Miroirs d'horaire",
  'settings.mirrors.intro':
    "Chaque appareil garde sa propre copie de l'horaire dans ses contrôles parentaux. " +
    "Quand c'est marqué périmé, l'horaire a changé ici et il faut le remettre à jour là-bas.",
  'settings.mirrors.ok': 'À jour',
  'settings.mirrors.stale': "Périmé — l'horaire a changé",
  'settings.mirrors.missing': 'Pas configuré',
  'settings.mirrors.unknown': 'État inconnu',
  'settings.mirrors.guide': 'Guide de configuration',

  'settings.audit.title': 'Journal des 7 derniers jours',
  'settings.audit.empty': 'Aucune action dans les 7 derniers jours.',

  // Audit sentences — «Maman a mis en pause “Tous les enfants” — 1 h — hier 18 h 02».
  'audit.actor.system': 'Le système',
  'audit.action.pause': '{actor} a mis en pause “{target}”',
  'audit.action.resume': "{actor} a remis l'internet pour “{target}”",
  'audit.action.block': '{actor} a bloqué “{target}”',
  'audit.action.unblock': '{actor} a débloqué “{target}”',
  'audit.action.override': '{actor} a donné du temps de plus à “{target}”',
  'audit.action.homework': '{actor} a lancé le mode devoirs pour “{target}”',
  'audit.action.homework_stop': '{actor} a arrêté le mode devoirs pour “{target}”',
  'audit.action.schedule': "{actor} a modifié l'horaire de “{target}”",
  'audit.action.slowlane': '{actor} a ralenti “{target}”',
  'audit.action.slowlane_lift': '{actor} a rétabli la vitesse de “{target}”',
  'audit.action.generic': '{actor} — {action} — “{target}”',
  'audit.when.today': "aujourd'hui {time}",
  'audit.when.yesterday': 'hier {time}',

  'language.label': 'Langue',
  'language.fr': 'Français',
  'language.en': 'English',
} as const;

export type MessageKey = keyof typeof fr;

const en: Record<MessageKey, string> = {
  'app.title': 'Screen Time',
  'app.tagline': 'The haus, under control.',

  'nav.home': 'Home',
  'nav.devices': 'Devices',
  'nav.schedule': 'Schedule',
  'nav.activity': 'Activity',
  'nav.settings': 'Settings',

  'common.loading': 'Loading…',
  'common.retry': 'Try again',
  'common.cancel': 'Cancel',
  'common.confirm': 'Confirm',
  'common.close': 'Close',

  'error.auth': 'Access denied — the token is no longer valid. Re-pair from Settings.',
  'error.network': "Can't reach the server. Make sure you're on the home network.",
  'error.server': 'The server returned an error. Nothing was changed.',
  'error.partial': "It didn't work everywhere — some devices didn't respond.",
  'error.failuresTitle': 'Failed devices ({count})',

  'home.pause.button': 'Pause the internet',
  'home.pause.sheetTitle': 'Pause the internet',
  'home.pause.who': 'Who for?',
  'home.pause.allKids': 'All the kids',
  'home.pause.duration': 'For how long?',
  'home.pause.dinner': 'Supper 1 hr',
  'home.pause.untilWake': 'Until morning',
  'home.pause.custom': 'Custom',
  'home.pause.customMinutes': 'Duration (minutes)',
  'home.pause.durationHint': 'Pick a duration to continue.',
  'home.pause.confirm': 'Pause now',

  'kid.status.ok': 'Active',
  'kid.status.warn': 'Winding down',
  'kid.status.bad': 'Blocked',
  'kid.curfewIn': 'Curfew in {time}',
  'kid.curfewAt': 'Curfew at {time}',
  'kid.noCurfew': 'No curfew today',
  'kid.pausedUntil': 'Paused until {time}',
  'kid.pausedUntilWake': 'Paused until morning',
  'kid.curfewActive': 'Curfew — back at {time}',
  'kid.curfewActiveNoWake': 'Curfew is on',
  'kid.bonusUntil': 'Bonus time until {time}',
  'kid.winddown': 'Winding down — curfew at {time}',
  'kid.homeworkUntil': 'Homework until {time}',
  'kid.budget.label': 'Screen budget',
  'kid.budget.remaining': '{duration} left today',
  'kid.budget.exhausted': 'No screen time left today',

  'quick.aria': 'Quick actions for {name}',
  'quick.plus15': '+15 min',
  'quick.plus30': '+30 min',
  'quick.homework': 'Homework',
  'quick.bedtime': 'Bedtime now',

  'devices.screens': 'Screens',
  'devices.shared': 'Shared devices',
  'devices.kids': "Kids' devices",
  'devices.block': 'Block',
  'devices.unblock': 'Unblock',
  'devices.overrideUntil': 'Unblocked until {time}',
  'devices.until': 'Until…',
  'devices.untilTitle': 'Keep {name} open',
  'devices.untilConfirm': 'Keep open',
  'devices.untilPresets': 'Tonight',
  'devices.untilClock': 'Or pick a time',
  'playtime.unconfigured': '{service} · not connected',
  'playtime.remaining': '{service} · {time} left',
  'playtime.open': '{service} · open',
  'playtime.locked': '{service} · locked · {reason}',
  'playtime.unclear': '{service} · {reason}',
  'playtime.reason.zero_limit': 'limit at zero',
  'playtime.reason.outside_window': 'outside the hours',
  'playtime.reason.limit_reached': 'time used up',
  'playtime.reason.limit_reached_logout': 'time used up',
  'playtime.reason.limit_reached_alarm': 'alarm only',
  'playtime.reason.limit_reached_notify_only': 'notify only',
  'playtime.reason.unrestricted': 'no limit',
  'playtime.reason.within_limit': 'within the limit',
  'playtime.reason.no_credentials': 'not connected',
  'playtime.reason.multiple_children': 'several children',
  'playtime.reason.multiple_devices': 'several consoles',
  'playtime.reason.platform_locked': 'parent lock',
  'playtime.reason.read_failed': 'read failed',
  'playtime.reason.unknown': 'unknown state',

  'hold.manual': 'Blocked manually by {by}',
  'hold.pause': 'Paused by {by}',
  'hold.homework': 'Blocked for homework by {by}',
  'hold.curfew': 'Blocked — curfew',
  'hold.generic': 'Blocked by {by}',
  'hold.expiresAt': 'expires at {time}',
  'hold.untilWake': 'expires at wake-up',

  'rung.network': 'network',
  'rung.mirror': 'mirror',
  'rung.agent': 'agent',
  'rung.stale': 'out of date',
  'rung.state.ok': 'active',
  'rung.state.stale': 'out of date',
  'rung.state.missing': 'not set up',
  'rung.state.unknown': 'unknown',

  'slowlane.action': 'Slow down',
  'slowlane.sheetTitle': 'Slow lane — {name}',
  'slowlane.speed': 'How fast?',
  'slowlane.mbit': '{mbit} Mbit/s',
  'slowlane.duration': 'For how long?',
  'slowlane.d30': '30 min',
  'slowlane.d60': '1 hr',
  'slowlane.d120': '2 hr',
  'slowlane.confirm': 'Slow down',
  'slowlane.active': 'Slowed to {mbit} Mbit/s · until {time}',
  'slowlane.lift': 'Restore full speed',
  'slowlane.hint': 'Pick a duration to continue.',

  'schedule.intro': 'Today — {date}',
  'schedule.holiday': 'Holiday — {name}',
  'schedule.layer.weekday': 'Weekdays',
  'schedule.layer.friday': 'Friday',
  'schedule.layer.saturday': 'Saturday',
  'schedule.layer.sunday': 'Sunday',
  'schedule.layer.weekend': 'Weekend',
  'schedule.layer.holiday': 'Holidays',
  'schedule.layer.study_mode': 'Study',
  'schedule.hint.weekday': 'Monday to Thursday.',
  'schedule.hint.weekend': 'Used only when Friday, Saturday, or Sunday is not set.',
  'schedule.hint.holiday': 'Holiday evenings, instead of that day.',
  'schedule.hint.study_mode': 'Overrides the other days while it is on.',
  'schedule.studyOn': 'On',
  'schedule.studyUntil': 'On until {date}',
  'schedule.studyExpired': 'That date has passed.',
  'schedule.effectiveNow': 'Active now',
  'schedule.times': 'Curfew {curfew} · wake {wake}',
  'schedule.notSet': 'Not set',
  'schedule.edit': 'Edit',
  'schedule.editTitle': '{name} — {layer}',
  'schedule.curfew': 'Curfew',
  'schedule.wake': 'Wake',
  'schedule.save': 'Save',
  'schedule.fillHint': 'Pick a curfew and a wake time to continue.',

  'activity.sectionGroups': 'By category',
  'activity.groups.entertainment': 'Entertainment',
  'activity.groups.games': 'Games',
  'activity.groups.gaming': 'Games',
  'activity.groups.educational': 'Educational',
  'activity.groups.social': 'Social',
  'activity.groups.streaming': 'Video',
  'activity.groups.video_streaming': 'Video',
  'activity.used': '{used} / {cap}',
  'activity.usedNoCap': '{used} · no limit',
  'activity.credits': 'Banked credits — {duration}',
  'activity.earned': 'Earned today — educational {edu} min · steps {steps} min',
  'activity.noBudget': 'No budget configured — time is tracked, not limited.',

  'settings.connection.title': 'Connection',
  'settings.connection.ok': 'Connected to the server',
  'settings.connection.checkedAt': 'checked at {time}',
  'settings.connection.down': "Can't reach the server",

  'settings.pairing.title': 'Phone access',
  'settings.pairing.staged': 'Waiting for activation',
  'settings.pairing.stagedHint':
    'For now the server is only reachable from this computer. ' +
    'As soon as remote access is switched on, the pairing code will show up here.',
  'settings.pairing.scan':
    "Scan this code with the phone's camera: the app will open already signed in.",
  'settings.pairing.qrAlt': 'Pairing QR code',
  'settings.pairing.noToken':
    'No access token stored on this device — the pairing code cannot be created.',

  'settings.mirrors.title': 'Schedule mirrors',
  'settings.mirrors.intro':
    'Each device keeps its own copy of the schedule in its parental controls. ' +
    'When one reads out of date, the schedule changed here and needs updating there.',
  'settings.mirrors.ok': 'Up to date',
  'settings.mirrors.stale': 'Out of date — the schedule changed',
  'settings.mirrors.missing': 'Not set up',
  'settings.mirrors.unknown': 'Unknown',
  'settings.mirrors.guide': 'Setup guide',

  'settings.audit.title': 'Last 7 days',
  'settings.audit.empty': 'No actions in the last 7 days.',

  'audit.actor.system': 'The system',
  'audit.action.pause': '{actor} paused “{target}”',
  'audit.action.resume': '{actor} turned the internet back on for “{target}”',
  'audit.action.block': '{actor} blocked “{target}”',
  'audit.action.unblock': '{actor} unblocked “{target}”',
  'audit.action.override': '{actor} gave extra time to “{target}”',
  'audit.action.homework': '{actor} started homework mode for “{target}”',
  'audit.action.homework_stop': '{actor} ended homework mode for “{target}”',
  'audit.action.schedule': '{actor} changed the schedule for “{target}”',
  'audit.action.slowlane': '{actor} slowed down “{target}”',
  'audit.action.slowlane_lift': '{actor} restored full speed for “{target}”',
  'audit.action.generic': '{actor} — {action} — “{target}”',
  'audit.when.today': 'today {time}',
  'audit.when.yesterday': 'yesterday {time}',

  'language.label': 'Language',
  'language.fr': 'Français',
  'language.en': 'English',
};

const dictionaries: Record<Locale, Record<MessageKey, string>> = {
  'fr-CA': fr,
  en,
};

// ── Locale state (tiny external store, React-friendly) ─────────

function readStoredLocale(): Locale {
  try {
    const raw = window.localStorage.getItem(LOCALE_STORAGE_KEY);
    if (raw === 'fr-CA' || raw === 'en') return raw;
  } catch {
    /* storage unavailable → default */
  }
  return DEFAULT_LOCALE;
}

let currentLocale: Locale = readStoredLocale();
const listeners = new Set<() => void>();

export function getLocale(): Locale {
  return currentLocale;
}

export function setLocale(locale: Locale): void {
  if (locale === currentLocale) return;
  currentLocale = locale;
  try {
    window.localStorage.setItem(LOCALE_STORAGE_KEY, locale);
  } catch {
    /* non-fatal — the toggle still works for this session */
  }
  document.documentElement.lang = locale;
  for (const fn of listeners) fn();
}

function subscribe(fn: () => void): () => void {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

/** React hook — re-renders the subtree when the locale flips. */
export function useLocale(): Locale {
  return useSyncExternalStore(subscribe, getLocale, getLocale);
}

// ── Translation ────────────────────────────────────────────────

/**
 * Translate a key in the current locale. `{name}` placeholders are
 * interpolated from `params`.
 */
export function t(key: MessageKey, params?: Record<string, string | number>): string {
  const template = dictionaries[currentLocale][key];
  if (!params) return template;
  return template.replace(/\{(\w+)\}/g, (match, name: string) => {
    const value = params[name];
    return value === undefined ? match : String(value);
  });
}

/** BCP-47 tag for Intl.* constructors (`Intl` everywhere — spec §P2). */
export function intlLocale(): string {
  return currentLocale === 'fr-CA' ? 'fr-CA' : 'en-CA';
}
