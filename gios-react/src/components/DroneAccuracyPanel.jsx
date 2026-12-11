import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { MapContainer, TileLayer, CircleMarker, Tooltip, useMap, useMapEvents } from 'react-leaflet';
import 'leaflet/dist/leaflet.css';
import { AlertTriangle, CheckCircle2, CircleHelp, Crosshair, Download, Loader2, XCircle } from 'lucide-react';
import {
  clearDroneCheckpointMark,
  droneAccuracyDownloads,
  droneProcessingUrl,
  getDroneAccuracyReport,
  listDroneCheckpoints,
  markDroneCheckpoint,
  updateDroneAccuracySettings,
} from '../api/giosApi';

const errorText = (err) => err?.response?.data?.detail || err?.message || 'Request failed';
const cm = (v) => (v === null || v === undefined ? '–' : `${Number(v).toFixed(1)} cm`);
const numOrNull = (v) => (v === '' || v === null || v === undefined ? null : Number(v));

function FitTo({ points }) {
  const map = useMap();
  useEffect(() => {
    if (!points.length) return;
    const lats = points.map((p) => p.lat);
    const lngs = points.map((p) => p.lng);
    map.fitBounds([[Math.min(...lats), Math.min(...lngs)], [Math.max(...lats), Math.max(...lngs)]], { padding: [30, 30], maxZoom: 21 });
  }, [map, points.length]); // eslint-disable-line react-hooks/exhaustive-deps
  return null;
}

function FlyTo({ target }) {
  const map = useMap();
  useEffect(() => {
    if (target) map.setView([target.lat, target.lng], Math.max(map.getZoom(), 21));
  }, [map, target]);
  return null;
}

function ClickToMark({ active, onMark }) {
  useMapEvents({
    click(e) {
      if (active) onMark(e.latlng);
    },
  });
  return null;
}

const CheckIcon = ({ passed }) => {
  if (passed === true) return <CheckCircle2 className="w-3.5 h-3.5 text-emerald-400 shrink-0" />;
  if (passed === false) return <XCircle className="w-3.5 h-3.5 text-rose-400 shrink-0" />;
  return <CircleHelp className="w-3.5 h-3.5 text-amber-300 shrink-0" />;
};

/**
 * Checkpoint accuracy for a finished processing run, tested to the ASPRS Positional
 * Accuracy Standards (Edition 2). Vertical errors are read from the elevation model
 * automatically; for horizontal errors the user clicks each checkpoint target on the
 * orthophoto.
 */
export default function DroneAccuracyPanel({ task, onChanged = null }) {
  const [report, setReport] = useState(null);
  const [targets, setTargets] = useState([]);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  const [marking, setMarking] = useState(null);
  const [focus, setFocus] = useState(null);
  const [settings, setSettings] = useState({ surface: 'dsm', surveyRmseHCm: '', surveyRmseVCm: '' });

  const taskId = task.taskId;
  const orthoTiles = task.layerUrls?.orthophoto ? droneProcessingUrl(task.layerUrls.orthophoto) : null;
  const downloads = useMemo(() => droneAccuracyDownloads(taskId), [taskId]);

  const load = useCallback(async () => {
    setError(null);
    try {
      const [rep, pts] = await Promise.all([getDroneAccuracyReport(taskId), listDroneCheckpoints(taskId)]);
      setReport(rep);
      setTargets(pts);
      setSettings({
        surface: rep.settings?.surface || 'dsm',
        surveyRmseHCm: rep.settings?.survey_rmse_h_cm ?? '',
        surveyRmseVCm: rep.settings?.survey_rmse_v_cm ?? '',
      });
    } catch (err) {
      setError(errorText(err));
    }
  }, [taskId]);

  useEffect(() => { load(); }, [load]);

  const run = async (fn) => {
    setBusy(true);
    setError(null);
    try {
      const fresh = await fn();
      if (fresh?.taskId) onChanged?.(fresh);
      await load();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  const saveSettings = () => run(() => updateDroneAccuracySettings(taskId, {
    surface: settings.surface,
    surveyRmseHCm: numOrNull(settings.surveyRmseHCm),
    surveyRmseVCm: numOrNull(settings.surveyRmseVCm),
  }));

  const mark = (latlng) => {
    const name = marking;
    setMarking(null);
    run(() => markDroneCheckpoint(taskId, name, { lat: latlng.lat, lng: latlng.lng }));
  };

  if (error && !report) {
    return <p className="text-xs text-rose-300">{error}</p>;
  }
  if (!report) {
    return <div className="flex items-center gap-2 text-xs text-slate-400"><Loader2 className="w-3.5 h-3.5 animate-spin" /> Loading the accuracy report…</div>;
  }

  const h = report.horizontal || {};
  const v = report.vertical || {};
  const rows = report.points || [];
  const hasDtm = Boolean(task.layerUrls?.dtm);

  return (
    <div className="space-y-3 border-t border-slate-800 pt-3">
      <div className="flex items-center justify-between">
        <div className="font-semibold text-slate-100 text-sm">Checkpoint accuracy</div>
        <div className="flex gap-3">
          <a href={downloads.pdf} className="flex items-center gap-1 text-xs text-sky-300 hover:text-sky-200"><Download className="w-3.5 h-3.5" /> PDF</a>
          <a href={downloads.csv} className="flex items-center gap-1 text-xs text-sky-300 hover:text-sky-200"><Download className="w-3.5 h-3.5" /> CSV</a>
        </div>
      </div>

      <div className="grid grid-cols-3 gap-2 text-center">
        <div className="rounded-lg bg-slate-900 p-2">
          <div className="text-[10px] text-slate-500">Horizontal RMSE</div>
          <div className="text-slate-100 font-semibold">{cm(h.rmse_h_cm)}</div>
          <div className="text-[10px] text-slate-400">{h.accuracy_class_cm ? `${h.accuracy_class_cm} cm class` : `${h.count || 0} marked`}</div>
        </div>
        <div className="rounded-lg bg-slate-900 p-2">
          <div className="text-[10px] text-slate-500">Vertical RMSE ({(v.surface || 'dsm').toUpperCase()})</div>
          <div className="text-slate-100 font-semibold">{cm(v.rmse_v_cm)}</div>
          <div className="text-[10px] text-slate-400">{v.accuracy_class_cm ? `${v.accuracy_class_cm} cm class` : `${v.count || 0} tested`}</div>
        </div>
        <div className="rounded-lg bg-slate-900 p-2">
          <div className="text-[10px] text-slate-500">3D RMSE</div>
          <div className="text-slate-100 font-semibold">{cm(report.rmse_3d_cm)}</div>
          <div className="text-[10px] text-slate-400">{report.checkpoint_count} checkpoints</div>
        </div>
      </div>

      {h.statement && <p className="text-[11px] text-slate-300">{h.statement}</p>}
      {v.statement && <p className="text-[11px] text-slate-300">{v.statement}</p>}

      <div className="space-y-1">
        {(report.checks || []).map((c) => (
          <div key={c.id} className="flex items-start gap-1.5 text-[11px] text-slate-300">
            <CheckIcon passed={c.passed} /> <span><b>{c.label}.</b> {c.detail}</span>
          </div>
        ))}
        {(report.warnings || []).map((w) => (
          <div key={w} className="flex items-start gap-1.5 text-[11px] text-amber-300">
            <AlertTriangle className="w-3.5 h-3.5 shrink-0" /> <span>{w}</span>
          </div>
        ))}
      </div>

      <div className="grid grid-cols-3 gap-2 items-end">
        <label className="block">
          <span className="text-[10px] text-slate-400">Test elevation on</span>
          <select value={settings.surface} onChange={(e) => setSettings((s) => ({ ...s, surface: e.target.value }))}
                  className="mt-1 w-full rounded-lg bg-slate-950 border border-slate-700 px-2 py-1.5 text-xs text-slate-100">
            <option value="dsm">DSM (hard, open ground)</option>
            {hasDtm && <option value="dtm">DTM (bare earth)</option>}
          </select>
        </label>
        <label className="block">
          <span className="text-[10px] text-slate-400">Checkpoint survey RMSE, horizontal (cm)</span>
          <input type="number" min="0" step="0.1" value={settings.surveyRmseHCm}
                 onChange={(e) => setSettings((s) => ({ ...s, surveyRmseHCm: e.target.value }))}
                 className="mt-1 w-full rounded-lg bg-slate-950 border border-slate-700 px-2 py-1.5 text-xs text-slate-100" />
        </label>
        <label className="block">
          <span className="text-[10px] text-slate-400">Checkpoint survey RMSE, vertical (cm)</span>
          <input type="number" min="0" step="0.1" value={settings.surveyRmseVCm}
                 onChange={(e) => setSettings((s) => ({ ...s, surveyRmseVCm: e.target.value }))}
                 className="mt-1 w-full rounded-lg bg-slate-950 border border-slate-700 px-2 py-1.5 text-xs text-slate-100" />
        </label>
      </div>
      <button onClick={saveSettings} disabled={busy}
              className="rounded-lg bg-slate-800 hover:bg-slate-700 disabled:opacity-40 px-3 py-1.5 text-xs text-slate-100">
        Recompute
      </button>

      {orthoTiles && targets.length > 0 && (
        <div className="space-y-1">
          <div className="text-[11px] text-slate-400">
            {marking
              ? <>Click the centre of target <b className="text-amber-300">{marking}</b> on the orthophoto.</>
              : 'Horizontal accuracy needs you to find each checkpoint target on the orthophoto. Pick Mark on a row, then click the target.'}
          </div>
          <div className={`h-72 rounded-lg overflow-hidden border ${marking ? 'border-amber-400 cursor-crosshair' : 'border-slate-700'}`}>
            <MapContainer center={[targets[0].lat, targets[0].lng]} zoom={19} maxZoom={23} style={{ height: '100%', width: '100%' }}>
              <TileLayer url={orthoTiles} maxZoom={23} />
              <FitTo points={targets} />
              <FlyTo target={focus} />
              <ClickToMark active={Boolean(marking)} onMark={mark} />
              {targets.map((t) => (
                <CircleMarker key={`s-${t.name}`} center={[t.lat, t.lng]} radius={6}
                              pathOptions={{ color: '#38bdf8', weight: 2, fillOpacity: 0 }}>
                  <Tooltip>{t.name}: surveyed position</Tooltip>
                </CircleMarker>
              ))}
              {targets.filter((t) => t.measured).map((t) => (
                <CircleMarker key={`m-${t.name}`} center={[t.measured.lat, t.measured.lng]} radius={3}
                              pathOptions={{ color: '#fbbf24', fillColor: '#fbbf24', fillOpacity: 1 }}>
                  <Tooltip>{t.name}: marked on the orthophoto</Tooltip>
                </CircleMarker>
              ))}
            </MapContainer>
          </div>
          <div className="text-[10px] text-slate-500">Blue rings are surveyed positions; yellow dots are where you marked the targets.</div>
        </div>
      )}

      <div className="max-h-56 overflow-auto">
        <table className="w-full text-[11px] text-slate-300">
          <thead className="text-slate-500">
            <tr><th className="text-left">Point</th><th>dX</th><th>dY</th><th>dZ</th><th /></tr>
          </thead>
          <tbody>
            {rows.map((r) => {
              const target = targets.find((t) => t.name === r.name);
              return (
                <tr key={r.name} className="border-t border-slate-800" title={r.note || ''}>
                  <td className="py-1">
                    <button className="hover:text-sky-300" onClick={() => target && setFocus({ ...target })}>{r.name}</button>
                    {r.note && <AlertTriangle className="inline w-3 h-3 ml-1 text-amber-300" />}
                  </td>
                  <td className="text-center">{cm(r.dx_cm)}</td>
                  <td className="text-center">{cm(r.dy_cm)}</td>
                  <td className="text-center">{cm(r.dz_cm)}</td>
                  <td className="text-right whitespace-nowrap">
                    {orthoTiles && target && (
                      <button disabled={busy} onClick={() => { setMarking(r.name); setFocus({ ...target }); }}
                              className="inline-flex items-center gap-1 text-sky-300 hover:text-sky-200 disabled:opacity-40">
                        <Crosshair className="w-3 h-3" /> {r.measured ? 'Re-mark' : 'Mark'}
                      </button>
                    )}
                    {r.measured && (
                      <button disabled={busy} onClick={() => run(() => clearDroneCheckpointMark(taskId, r.name))}
                              className="ml-2 text-slate-400 hover:text-rose-300 disabled:opacity-40">Clear</button>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      {error && <p className="text-xs text-rose-300">{error}</p>}
    </div>
  );
}
