/*
 * The home's own names for what the engine calls `kids`, `shared`, a key or a
 * device code. All of them come from the engine; no family is written here.
 */

import { t } from './i18n';
import type { StatusResponse } from './types';

export type Names = Map<string, string>;

export function targetNames(status: StatusResponse | null): Names {
  const names: Names = new Map([
    ['kids', t('home.pause.allKids')],
    ['shared', t('devices.shared')],
  ]);
  if (status === null) return names;
  for (const child of status.children) names.set(child.name, child.name);
  for (const screen of status.screens) names.set(screen.key, screen.name);
  for (const device of status.shared_devices) names.set(device.mac, device.name);
  if (status.shared_devices.length > 0) {
    names.set('shared', status.shared_devices.map((device) => device.name).join(', '));
  }
  return names;
}
