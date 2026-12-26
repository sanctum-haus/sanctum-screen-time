/*
 * i18n — fr-CA default, EN toggle. EVERY UI string goes through t()
 * (no hardcoded UI copy).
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

  // One line per kind of failure. The engine's own words follow it.
  'error.auth':
    "Accès refusé. Ouvre l'application avec un nouveau code, depuis un appareil déjà connecté.",
  'error.locked': "Déverrouille d'abord le contrôle parental sur l'ordinateur.",
  'error.refused': 'Le serveur refuse cette action.',
  'error.network': 'Impossible de joindre le serveur. Vérifie que tu es sur le réseau de la maison.',
  'error.server': 'Le serveur a renvoyé une erreur.',
  'error.partial': "Appareils qui n'ont pas obéi : {count}",
  'error.action': 'Ta dernière action :',
  'error.late': "Une action sur un autre écran n'a pas marché :",

  // Home: the screen for the parents.
  'home.pause.button': 'Pause internet',
  'home.pause.sheetTitle': 'Pause internet',
  'home.pause.who': 'Pour qui?',
  'home.pause.allKids': 'Tous les enfants',
  'home.pause.note': "Les écrans et les appareils partagés s'arrêtent aussi, pour tout le monde.",
  'home.pause.duration': 'Pour combien de temps?',
  'home.pause.dinner': 'Souper 1 h',
  'home.pause.untilWake': "Jusqu'au réveil",
  'home.pause.custom': 'Personnalisé',
  'home.pause.customMinutes': 'Durée (1 à 1440 minutes)',
  'home.pause.durationHint': 'Choisis une durée pour continuer.',
  'home.pause.confirm': 'Mettre en pause',
  'home.pause.also': 'En pause aussi, pour tout le monde : {list}.',
  'home.pause.nobody': "{name} n'a aucun appareil à mettre en pause.",
  'home.resume.button': 'Reprendre internet',
  'home.resume.also': 'Ouvert aussi, pour tout le monde : {list}.',
  'home.resume.still': 'Encore bloqué : {list}.',
  'home.resume.curfew': '{name} (couvre-feu)',
  'home.resume.manual': '{name} (bloqué par un parent)',

  'kid.status.ok': 'Actif',
  'kid.status.winddown': 'Bientôt le dodo',
  'kid.status.stillOpen': 'Encore ouvert',
  'kid.status.warn': 'Ralenti',
  'kid.status.bad': 'Bloqué',
  'kid.curfewIn': 'Couvre-feu dans {time}',
  'kid.curfewAt': 'Couvre-feu à {time}',
  'kid.noCurfew': "Pas de couvre-feu aujourd'hui",
  'kid.pausedUntil': "En pause jusqu'à {time}",
  'kid.pausedUntilWake': "En pause jusqu'au réveil, {time}",
  'kid.pausedThenCurfew': "En pause, puis couvre-feu jusqu'à {time}",
  'kid.blockedUntil': "Bloqué par un parent jusqu'à {time}",
  'kid.blockedThenCurfew': "Bloqué par un parent, puis couvre-feu jusqu'à {time}",
  'kid.curfewActive': 'Couvre-feu, de retour à {time}',
  'kid.curfewNotObeyed': 'Couvre-feu, mais ses appareils ne sont pas bloqués',
  'kid.bonusUntil': "Temps bonus jusqu'à {time}",
  'kid.bonusUntilWake': "Temps bonus jusqu'au réveil, {time}",
  'kid.bonusNotObeyed': "Temps bonus jusqu'à {time}, mais ses appareils sont encore bloqués",
  'kid.homeworkUntil': "Devoirs jusqu'à {time}",
  'kid.limitsClosed': 'Bloqué par une limite : {list}',
  'kid.budget.label': "Budget d'écran",
  // Its day begins at noon, so in the morning these are the minutes of yesterday.
  'kid.budget.remaining': 'Budget : il reste {duration}',
  'kid.budget.exhausted': "Budget d'écran épuisé",
  'kid.budget.countedOnly': 'compté, pas appliqué',

  'quick.aria': 'Actions rapides pour {name}',
  'quick.plus15': '+15 min',
  'quick.plus30': '+30 min',
  'quick.homework': 'Devoirs',
  'quick.homeworkStop': 'Fin des devoirs',
  'quick.bedtime': 'Dodo maintenant',
  'quick.resume': 'Reprendre',
  'quick.unblock': 'Débloquer',

  // Devices: per row what holds it, how firmly, block/unblock, slow lane.
  'devices.screens': 'Écrans',
  'devices.shared': 'Appareils partagés',
  'devices.kids': 'Appareils des enfants',
  'devices.kidsNote': "Les données cellulaires d'un téléphone ne sont pas coupées.",
  'devices.none': 'Aucun appareil connu pour cet écran',
  'devices.block': 'Bloquer',
  'devices.unblock': 'Débloquer',
  'devices.overrideUntil': "Débloqué jusqu'à {time}",
  'devices.overrideUntilWake': "Débloqué jusqu'au réveil, {time}",
  'devices.until': "Jusqu'à…",
  'devices.untilTitle': "Laisser l'accès ouvert : {name}",
  'devices.untilConfirm': 'Laisser ouvert',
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

  // HoldBadge: «Bloqué par un parent · depuis 19 h 30 · jusqu'à demain 9 h 00».
  'hold.manual': 'Bloqué par un parent',
  'hold.pause': 'En pause',
  'hold.curfew': 'Couvre-feu',
  'hold.other': 'Bloqué',
  'hold.since': 'depuis {time}',
  'hold.until': "jusqu'à {time}",
  'hold.thenCurfew': "puis couvre-feu jusqu'à {time}",

  // CoverageBadges: how firmly the network can close a device.
  'coverage.hardPause': 'Coupe son accès à internet par la maison',
  'coverage.services': 'Coupe certains services',
  'coverage.presence': 'Suivi seulement, aucun blocage',
  'coverage.confirmed': 'blocage confirmé',
  'coverage.confirmedSome': 'confirmé sur {count} de {total}',
  'coverage.unconfirmed': 'pas encore confirmé',

  // Slow lane: throttle, never a block.
  'slowlane.action': 'Ralentir',
  'slowlane.sheetTitle': 'Voie lente : {name}',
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

  // Schedule: the standing week.
  'schedule.intro': "Aujourd'hui : {date}",
  // An exam period stands in the calendar too, and it is no day off.
  'schedule.holiday': 'Au calendrier : {name}',
  'schedule.layer.weekday': 'Semaine',
  'schedule.layer.friday': 'Vendredi',
  'schedule.layer.saturday': 'Samedi',
  'schedule.layer.sunday': 'Dimanche',
  'schedule.layer.weekend': 'Fin de semaine',
  'schedule.layer.holiday': 'Congés',
  'schedule.layer.study_mode': 'Études',
  'schedule.hint.weekday': "Lundi au jeudi, et dimanche s'il n'est pas défini.",
  'schedule.hint.weekend':
    "Si vendredi ou samedi n'est pas défini, et le dimanche matin si dimanche n'est pas défini.",
  'schedule.hint.holiday': "La veille d'un jour de congé, à la place du jour.",
  'schedule.hint.study_mode': "Passe devant les autres jours tant que c'est activé.",
  'schedule.studyOn': 'Activé',
  'schedule.studyUntil': "Activé jusqu'au {date}",
  'schedule.studyExpired': 'La date est passée.',
  'schedule.effectiveNow': 'En vigueur',
  'schedule.effectiveHours': 'En ce moment : couvre-feu {curfew} · réveil {wake}',
  'schedule.times': 'Couvre-feu {curfew} · réveil {wake}',
  'schedule.notSet': 'Pas défini',
  'schedule.edit': 'Modifier',
  'schedule.editTitle': '{name} · {layer}',
  'schedule.curfew': 'Couvre-feu',
  'schedule.wake': 'Réveil',
  'schedule.save': 'Enregistrer',
  'schedule.fillHint': 'Choisis le couvre-feu et le réveil pour continuer.',
  'schedule.fromNoon': 'Cette ligne vaut pour ce jour seulement : choisis un couvre-feu à partir de midi.',

  // Activity: minutes per category, and the budget.
  'activity.sectionGroups': 'Par catégorie',
  'activity.notEnforced': 'Les limites sont comptées, pas appliquées.',
  'activity.groups.gaming': 'Jeux',
  'activity.groups.video_streaming': 'Vidéo',
  'activity.groups.social': 'Réseaux sociaux',
  'activity.groups.educational': 'Éducatif',
  'activity.groups.messaging': 'Messagerie',
  'activity.groups.audio': 'Musique et audio',
  'activity.groups.adult': 'Contenu adulte',
  'activity.groups.activity': 'En ligne, service inconnu',
  'activity.used': '{used} / {cap}',
  'activity.usedNoCap': '{used} · sans limite',
  'activity.credits': 'Crédits en banque : {duration}',
  'activity.earned': "Gagné aujourd'hui : éducatif {edu} min · marche {steps} min",
  'activity.noBudget': "Pas de budget d'écran pour cet enfant.",

  // Settings: connexion, jumelage, miroirs, journal.
  'settings.connection.title': 'Connexion',
  'settings.connection.ok': 'Connecté au serveur',
  'settings.connection.checkedAt': 'vérifié à {time}',
  'settings.connection.down': 'Serveur injoignable',

  'settings.pairing.title': 'Accès téléphone',
  'settings.pairing.staged': 'Pas de code sur cette adresse',
  'settings.pairing.stagedHint':
    "Le code de jumelage n'apparaît pas sur localhost. Ouvre l'application avec l'adresse " +
    'que ton téléphone utilise, sur un appareil qui a déjà le jeton.',
  'settings.pairing.scan':
    "Scanne ce code avec la caméra du téléphone : l'application va s'ouvrir déjà connectée.",
  'settings.pairing.qrAlt': 'Code QR de jumelage',
  'settings.pairing.noToken':
    "Aucun jeton d'accès sur cet appareil : impossible de créer le code de jumelage.",
  'settings.pairing.refused':
    "Ce jeton n'est plus valide. Scanne un nouveau code depuis un appareil qui fonctionne encore.",

  'settings.mirrors.title': "Miroirs d'horaire",
  'settings.mirrors.intro':
    "Chaque appareil garde sa propre copie de l'horaire dans ses contrôles parentaux. " +
    "Le serveur ne peut pas la voir. Quand l'horaire change ici, refais la copie là-bas, " +
    "puis touche «\u00a0C'est copié\u00a0».",
  'settings.mirrors.ok': 'À jour',
  'settings.mirrors.stale': "Périmé, l'horaire a changé",
  'settings.mirrors.missing': 'Pas configuré',
  'settings.mirrors.guide': 'Guide de configuration',
  'settings.mirrors.done': "C'est copié",
  'settings.mirrors.sheetTitle': 'Horaire : {name}',
  'settings.mirrors.where': 'Où as-tu fait la copie?',

  'settings.audit.title': 'Journal des 7 derniers jours',
  'settings.audit.empty': 'Aucune action dans les 7 derniers jours.',

  // The log: «Pause · Tous les enfants · 1 h», then «hier 18 h 02 · un parent».
  'audit.what.pause': 'Pause',
  'audit.what.resume': 'Fin de la pause',
  'audit.what.block': 'Blocage',
  'audit.what.unblock': 'Déblocage',
  'audit.what.override': 'Temps de plus',
  'audit.what.homework': 'Devoirs',
  'audit.what.homeworkStop': 'Fin des devoirs',
  'audit.what.schedule': "Changement d'horaire",
  'audit.what.slowlane': 'Voie lente',
  'audit.what.slowlaneEnd': 'Fin de la voie lente',
  'audit.what.mirror': "Copie de l'horaire",
  'audit.what.holidayAdd': "Ajout d'un congé",
  'audit.what.holidayRemove': "Retrait d'un congé",
  'audit.what.reload': 'Relecture des réglages',
  'audit.untilWake': "jusqu'au réveil",
  'audit.actor.parent': 'un parent',
  // A program there and a parent there look the same to the engine.
  'audit.actor.server': "depuis l'ordinateur du serveur",
  'audit.actor.unknown': 'inconnu',
  'audit.actor.unknownAt': 'inconnu ({from})',
  'audit.result.partly': 'en partie',
  'audit.result.refused': 'refusé',
  'audit.result.failed': 'échec',

  'when.today': "aujourd'hui {time}",
  'when.yesterday': 'hier {time}',
  'when.tomorrow': 'demain {time}',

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

  'error.auth': 'Access denied. Open the app with a new code, from a device that is signed in.',
  'error.locked': 'First unlock the parental controls on the computer.',
  'error.refused': 'The server refuses this action.',
  'error.network': "Can't reach the server. Make sure you're on the home network.",
  'error.server': 'The server returned an error.',
  'error.partial': "Devices that didn't obey: {count}",
  'error.action': 'Your last action:',
  'error.late': 'An action on another screen failed:',

  'home.pause.button': 'Pause the internet',
  'home.pause.sheetTitle': 'Pause the internet',
  'home.pause.who': 'Who for?',
  'home.pause.allKids': 'All the kids',
  'home.pause.note': 'The screens and the shared devices stop too, for everyone.',
  'home.pause.duration': 'For how long?',
  'home.pause.dinner': 'Supper 1 hr',
  'home.pause.untilWake': 'Until wake-up',
  'home.pause.custom': 'Custom',
  'home.pause.customMinutes': 'Duration (1 to 1440 minutes)',
  'home.pause.durationHint': 'Pick a duration to continue.',
  'home.pause.confirm': 'Pause now',
  'home.pause.also': 'Also paused, for everyone: {list}.',
  'home.pause.nobody': '{name} has no device to pause.',
  'home.resume.button': 'Resume the internet',
  'home.resume.also': 'Also open, for everyone: {list}.',
  'home.resume.still': 'Still blocked: {list}.',
  'home.resume.curfew': '{name} (curfew)',
  'home.resume.manual': '{name} (blocked by a parent)',

  'kid.status.ok': 'Active',
  'kid.status.winddown': 'Bedtime soon',
  'kid.status.stillOpen': 'Still open',
  'kid.status.warn': 'Slowed down',
  'kid.status.bad': 'Blocked',
  'kid.curfewIn': 'Curfew in {time}',
  'kid.curfewAt': 'Curfew at {time}',
  'kid.noCurfew': 'No curfew today',
  'kid.pausedUntil': 'Paused until {time}',
  'kid.pausedUntilWake': 'Paused until wake-up, {time}',
  'kid.pausedThenCurfew': 'Paused, then curfew until {time}',
  'kid.blockedUntil': 'Blocked by a parent until {time}',
  'kid.blockedThenCurfew': 'Blocked by a parent, then curfew until {time}',
  'kid.curfewActive': 'Curfew, back at {time}',
  'kid.curfewNotObeyed': 'Curfew, but the devices are not blocked',
  'kid.bonusUntil': 'Bonus time until {time}',
  'kid.bonusUntilWake': 'Bonus time until wake-up, {time}',
  'kid.bonusNotObeyed': 'Bonus time until {time}, but the devices are still blocked',
  'kid.homeworkUntil': 'Homework until {time}',
  'kid.limitsClosed': 'Blocked by a limit: {list}',
  'kid.budget.label': 'Screen budget',
  'kid.budget.remaining': 'Budget: {duration} left',
  'kid.budget.exhausted': 'Screen budget used up',
  'kid.budget.countedOnly': 'counted, not enforced',

  'quick.aria': 'Quick actions for {name}',
  'quick.plus15': '+15 min',
  'quick.plus30': '+30 min',
  'quick.homework': 'Homework',
  'quick.homeworkStop': 'End homework',
  'quick.bedtime': 'Bedtime now',
  'quick.resume': 'Resume',
  'quick.unblock': 'Unblock',

  'devices.screens': 'Screens',
  'devices.shared': 'Shared devices',
  'devices.kids': "Kids' devices",
  'devices.kidsNote': "A phone's mobile data is not cut.",
  'devices.none': 'No known device for this screen',
  'devices.block': 'Block',
  'devices.unblock': 'Unblock',
  'devices.overrideUntil': 'Unblocked until {time}',
  'devices.overrideUntilWake': 'Unblocked until wake-up, {time}',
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

  'hold.manual': 'Blocked by a parent',
  'hold.pause': 'Paused',
  'hold.curfew': 'Curfew',
  'hold.other': 'Blocked',
  'hold.since': 'since {time}',
  'hold.until': 'until {time}',
  'hold.thenCurfew': 'then curfew until {time}',

  'coverage.hardPause': 'Cuts its internet at home',
  'coverage.services': 'Stops some services',
  'coverage.presence': 'Tracked only, no block',
  'coverage.confirmed': 'block confirmed',
  'coverage.confirmedSome': 'confirmed on {count} of {total}',
  'coverage.unconfirmed': 'not confirmed yet',

  'slowlane.action': 'Slow down',
  'slowlane.sheetTitle': 'Slow lane: {name}',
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

  'schedule.intro': 'Today: {date}',
  'schedule.holiday': 'On the calendar: {name}',
  'schedule.layer.weekday': 'Weekdays',
  'schedule.layer.friday': 'Friday',
  'schedule.layer.saturday': 'Saturday',
  'schedule.layer.sunday': 'Sunday',
  'schedule.layer.weekend': 'Weekend',
  'schedule.layer.holiday': 'Holidays',
  'schedule.layer.study_mode': 'Study',
  'schedule.hint.weekday': 'Monday to Thursday, and Sunday when it is not set.',
  'schedule.hint.weekend':
    'When Friday or Saturday is not set, and on Sunday morning when Sunday is not set.',
  'schedule.hint.holiday': 'The evening before a day off, instead of that day.',
  'schedule.hint.study_mode': 'Overrides the other days while it is on.',
  'schedule.studyOn': 'On',
  'schedule.studyUntil': 'On until {date}',
  'schedule.studyExpired': 'That date has passed.',
  'schedule.effectiveNow': 'Active now',
  'schedule.effectiveHours': 'Right now: curfew {curfew} · wake {wake}',
  'schedule.times': 'Curfew {curfew} · wake {wake}',
  'schedule.notSet': 'Not set',
  'schedule.edit': 'Edit',
  'schedule.editTitle': '{name} · {layer}',
  'schedule.curfew': 'Curfew',
  'schedule.wake': 'Wake',
  'schedule.save': 'Save',
  'schedule.fillHint': 'Pick a curfew and a wake time to continue.',
  'schedule.fromNoon': 'This row counts for that day alone: pick a curfew from noon on.',

  'activity.sectionGroups': 'By category',
  'activity.notEnforced': 'The limits are counted, not enforced.',
  'activity.groups.gaming': 'Games',
  'activity.groups.video_streaming': 'Video',
  'activity.groups.social': 'Social',
  'activity.groups.educational': 'Educational',
  'activity.groups.messaging': 'Messaging',
  'activity.groups.audio': 'Music and audio',
  'activity.groups.adult': 'Adult content',
  'activity.groups.activity': 'Online, unknown service',
  'activity.used': '{used} / {cap}',
  'activity.usedNoCap': '{used} · no limit',
  'activity.credits': 'Banked credits: {duration}',
  'activity.earned': 'Earned today: educational {edu} min · steps {steps} min',
  'activity.noBudget': 'No screen budget for this child.',

  'settings.connection.title': 'Connection',
  'settings.connection.ok': 'Connected to the server',
  'settings.connection.checkedAt': 'checked at {time}',
  'settings.connection.down': "Can't reach the server",

  'settings.pairing.title': 'Phone access',
  'settings.pairing.staged': 'No code at this address',
  'settings.pairing.stagedHint':
    'The pairing code does not show on localhost. Open the app at the address ' +
    'that your phone uses, on a device that already has the token.',
  'settings.pairing.scan':
    "Scan this code with the phone's camera: the app will open already signed in.",
  'settings.pairing.qrAlt': 'Pairing QR code',
  'settings.pairing.noToken':
    'No access token on this device: the pairing code cannot be created.',
  'settings.pairing.refused':
    'This token is no longer valid. Scan a new code from a device that still works.',

  'settings.mirrors.title': 'Schedule mirrors',
  'settings.mirrors.intro':
    'Each device keeps its own copy of the schedule in its parental controls. ' +
    'The server cannot see that copy. When the schedule changes here, copy it there again, ' +
    'then tap “I copied it”.',
  'settings.mirrors.ok': 'Up to date',
  'settings.mirrors.stale': 'Out of date, the schedule changed',
  'settings.mirrors.missing': 'Not set up',
  'settings.mirrors.guide': 'Setup guide',
  'settings.mirrors.done': 'I copied it',
  'settings.mirrors.sheetTitle': 'Schedule of {name}',
  'settings.mirrors.where': 'Where did you copy it?',

  'settings.audit.title': 'Last 7 days',
  'settings.audit.empty': 'No actions in the last 7 days.',

  'audit.what.pause': 'Pause',
  'audit.what.resume': 'End of the pause',
  'audit.what.block': 'Block',
  'audit.what.unblock': 'Unblock',
  'audit.what.override': 'More time',
  'audit.what.homework': 'Homework',
  'audit.what.homeworkStop': 'End of homework',
  'audit.what.schedule': 'Schedule change',
  'audit.what.slowlane': 'Slow lane',
  'audit.what.slowlaneEnd': 'End of the slow lane',
  'audit.what.mirror': 'Copy of the schedule',
  'audit.what.holidayAdd': 'Add a holiday',
  'audit.what.holidayRemove': 'Remove a holiday',
  'audit.what.reload': 'Read the settings again',
  'audit.untilWake': 'until wake-up',
  'audit.actor.parent': 'a parent',
  'audit.actor.server': "from the server's computer",
  'audit.actor.unknown': 'unknown',
  'audit.actor.unknownAt': 'unknown ({from})',
  'audit.result.partly': 'in part',
  'audit.result.refused': 'refused',
  'audit.result.failed': 'failed',

  'when.today': 'today {time}',
  'when.yesterday': 'yesterday {time}',
  'when.tomorrow': 'tomorrow {time}',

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

/** BCP-47 tag for Intl.* constructors (`Intl` everywhere). */
export function intlLocale(): string {
  return currentLocale === 'fr-CA' ? 'fr-CA' : 'en-CA';
}
