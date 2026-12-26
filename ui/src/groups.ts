/* The groups in which the engine counts screen time (its activity/category_map.py). */

import { t, type MessageKey } from './i18n';

const GROUP_LABELS: Record<string, MessageKey> = {
  gaming: 'activity.groups.gaming',
  video_streaming: 'activity.groups.video_streaming',
  social: 'activity.groups.social',
  educational: 'activity.groups.educational',
  messaging: 'activity.groups.messaging',
  audio: 'activity.groups.audio',
  adult: 'activity.groups.adult',
  activity: 'activity.groups.activity',
};

/** Translated group name; unknown engine groups fall back to the raw key. */
export function groupLabel(group: string): string {
  const key = GROUP_LABELS[group];
  return key === undefined ? group : t(key);
}
