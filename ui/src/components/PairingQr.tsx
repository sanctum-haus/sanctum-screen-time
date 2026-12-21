/*
 * PairingQr — the pairing QR rendered locally as inline SVG (plan Task 5:
 * lib-free canvas impl or tiny dep — this is the tiny-dep path, encoded
 * on-device by qrcode-generator, drawn by us).
 *
 * Black-on-white is FUNCTIONAL here, not decoration: phone cameras need
 * the contrast and the 4-module quiet zone to lock on.
 */

import { useMemo } from 'react';
import { t } from '../i18n';
import { qrModules } from '../pairing';

const QUIET_ZONE = 4;

export function PairingQr({ url }: { url: string }) {
  const { d, size } = useMemo(() => {
    const modules = qrModules(url);
    const segments: string[] = [];
    modules.forEach((row, r) => {
      row.forEach((dark, c) => {
        if (dark) segments.push(`M${c + QUIET_ZONE} ${r + QUIET_ZONE}h1v1h-1z`);
      });
    });
    return { d: segments.join(''), size: modules.length + QUIET_ZONE * 2 };
  }, [url]);

  return (
    <svg
      className="pairing-qr"
      viewBox={`0 0 ${size} ${size}`}
      role="img"
      aria-label={t('settings.pairing.qrAlt')}
      shapeRendering="crispEdges"
    >
      <rect width={size} height={size} fill="#ffffff" />
      <path d={d} fill="#000000" />
    </svg>
  );
}
