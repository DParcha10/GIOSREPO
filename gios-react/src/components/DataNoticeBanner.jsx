import React, { useEffect, useState } from 'react';
import { AlertTriangle, X } from 'lucide-react';

export const DATA_NOTICE_EVENT = 'tiepoint:data-notice';

/**
 * Shows when the server answered with generated (simulated) data instead of a measurement.
 * The server labels such responses with the X-Tiepoint-Data headers; giosApi turns them
 * into a window event that this banner listens for.
 */
export default function DataNoticeBanner() {
  const [notice, setNotice] = useState(null);

  useEffect(() => {
    const onNotice = (e) => setNotice(e.detail);
    window.addEventListener(DATA_NOTICE_EVENT, onNotice);
    return () => window.removeEventListener(DATA_NOTICE_EVENT, onNotice);
  }, []);

  if (!notice) return null;
  return (
    <div role="status"
         className="fixed bottom-4 left-4 z-[9999] max-w-md flex items-start gap-2 rounded-xl border border-amber-500/50 bg-amber-950/95 p-3 text-xs text-amber-100 shadow-lg">
      <AlertTriangle className="w-4 h-4 shrink-0 text-amber-300" />
      <div>
        <div className="font-semibold">{notice.kind === 'synthetic-fallback' ? 'Generated data shown' : 'Simulated result'}</div>
        <div className="mt-0.5 text-amber-200/90">{notice.text}</div>
      </div>
      <button onClick={() => setNotice(null)} aria-label="Dismiss" className="text-amber-300 hover:text-amber-100">
        <X className="w-4 h-4" />
      </button>
    </div>
  );
}
