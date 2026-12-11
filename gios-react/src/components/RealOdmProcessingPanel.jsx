import React, { useCallback, useEffect, useRef, useState } from 'react';
import { AlertTriangle, CheckCircle2, Download, Layers, Loader2, RotateCcw, Upload, X } from 'lucide-react';
import {
  cancelDroneProcessingTask,
  createDroneProcessingTask,
  droneProcessingUrl,
  getDroneProcessingNode,
  getDroneProcessingTask,
  listDroneProcessingTasks,
  restartDroneProcessingTask,
} from '../api/giosApi';
import DroneAccuracyPanel from './DroneAccuracyPanel';

const POLL_MS = 5000;
const ACTIVE = new Set(['queued', 'running', 'restarting']);

const ASSETS = [
  ['orthophotoCogUrl', 'Orthophoto (COG)'],
  ['dsmCogUrl', 'DSM (COG)'],
  ['dtmCogUrl', 'DTM (COG)'],
  ['pointCloudLazUrl', 'Point cloud (LAZ)'],
  ['qualityReportPdfUrl', 'Quality report (PDF)'],
];

const errorText = (err) => err?.response?.data?.detail || err?.message || 'Request failed';

const formatSeconds = (s) => {
  if (!s) return '0s';
  const m = Math.floor(s / 60);
  return m ? `${m}m ${Math.round(s % 60)}s` : `${Math.round(s)}s`;
};

/**
 * Real OpenDroneMap processing: pick photos (and optionally a gcp_list.txt),
 * upload them, follow the NodeODM run and put the results on the map.
 */
export default function RealOdmProcessingPanel({ onApplyTileLayer = null }) {
  const [node, setNode] = useState(null);
  const [images, setImages] = useState([]);
  const [gcpFile, setGcpFile] = useState(null);
  const [checkpointNames, setCheckpointNames] = useState('');
  const [checkpointFile, setCheckpointFile] = useState(null);
  const [projectName, setProjectName] = useState('Drone survey');
  const [featureQuality, setFeatureQuality] = useState('');
  const [uploadPct, setUploadPct] = useState(null);
  const [error, setError] = useState(null);
  const [tasks, setTasks] = useState([]);
  const [selectedId, setSelectedId] = useState(null);
  const pollRef = useRef(null);

  const selected = tasks.find((t) => t.taskId === selectedId) || null;

  const refreshList = useCallback(async () => {
    try {
      const list = await listDroneProcessingTasks();
      setTasks(list);
      setSelectedId((cur) => cur || list[0]?.taskId || null);
    } catch (err) {
      setError(errorText(err));
    }
  }, []);

  useEffect(() => {
    getDroneProcessingNode().then(setNode).catch((err) => setNode({ configured: false, reachable: false, message: errorText(err) }));
    refreshList();
  }, [refreshList]);

  // Poll the selected task while it is still running.
  useEffect(() => {
    clearInterval(pollRef.current);
    if (!selected || !ACTIVE.has(selected.status)) return undefined;
    pollRef.current = setInterval(async () => {
      try {
        const fresh = await getDroneProcessingTask(selected.taskId);
        setTasks((prev) => prev.map((t) => (t.taskId === fresh.taskId ? fresh : t)));
      } catch (err) {
        setError(errorText(err));
      }
    }, POLL_MS);
    return () => clearInterval(pollRef.current);
  }, [selected?.taskId, selected?.status]);

  const handleSubmit = async () => {
    setError(null);
    if (images.length < 3) {
      setError('Pick at least 3 overlapping photos.');
      return;
    }
    setUploadPct(0);
    try {
      const options = featureQuality ? { featureQuality } : undefined;
      const task = await createDroneProcessingTask({
        images,
        gcpFile,
        checkpointNames,
        checkpointFile,
        projectName,
        options,
        onUploadProgress: (e) => e.total && setUploadPct(Math.round((e.loaded / e.total) * 100)),
      });
      setTasks((prev) => [task, ...prev]);
      setSelectedId(task.taskId);
      setImages([]);
      setGcpFile(null);
      setCheckpointNames('');
      setCheckpointFile(null);
    } catch (err) {
      setError(errorText(err));
    } finally {
      setUploadPct(null);
    }
  };

  const act = async (fn) => {
    setError(null);
    try {
      await fn(selected.taskId);
      const fresh = await getDroneProcessingTask(selected.taskId);
      setTasks((prev) => prev.map((t) => (t.taskId === fresh.taskId ? fresh : t)));
    } catch (err) {
      setError(errorText(err));
    }
  };

  const ready = node?.configured && node?.reachable;
  const canUpload = Boolean(node?.configured);
  const totalMb = images.reduce((sum, f) => sum + f.size, 0) / (1024 * 1024);

  return (
    <div className="grid grid-cols-1 lg:grid-cols-2 gap-5 text-sm">
      <div className="space-y-4">
        <div className={`p-3 rounded-xl border text-xs ${ready ? 'border-emerald-500/40 bg-emerald-500/10 text-emerald-200' : 'border-amber-500/40 bg-amber-500/10 text-amber-200'}`}>
          {node === null && 'Checking the processing node…'}
          {node && ready && `Processing node ready: ${node.engine?.toUpperCase()} ${node.engine_version}, ${node.cpu_cores} CPU cores, ${node.queue_count} task(s) queued.`}
          {node && node.configured && !node.reachable && 'Your processing computer is offline right now. You can still upload: the job waits here and starts by itself when it comes back online.'}
          {node && !node.configured && (node.message || 'Drone processing is not set up on this server.')}
        </div>

        <label className="block">
          <span className="text-xs text-slate-400">Project name</span>
          <input value={projectName} onChange={(e) => setProjectName(e.target.value)}
                 className="mt-1 w-full rounded-lg bg-slate-950 border border-slate-700 px-3 py-2 text-slate-100" />
        </label>

        <label className="block">
          <span className="text-xs text-slate-400">Drone photos (JPEG, TIFF, PNG or DNG; at least 3, with GPS tags or a GCP file)</span>
          <input type="file" multiple accept=".jpg,.jpeg,.tif,.tiff,.png,.dng"
                 onChange={(e) => setImages(Array.from(e.target.files || []))}
                 className="mt-1 block w-full text-xs text-slate-300 file:mr-3 file:rounded-lg file:border-0 file:bg-sky-600 file:px-3 file:py-1.5 file:text-white" />
          {images.length > 0 && (
            <span className="text-[11px] text-slate-400">{images.length} photos, {totalMb.toFixed(1)} MB</span>
          )}
        </label>

        <label className="block">
          <span className="text-xs text-slate-400">Ground control points (optional OpenDroneMap gcp_list.txt)</span>
          <input type="file" accept=".txt" onChange={(e) => setGcpFile(e.target.files?.[0] || null)}
                 className="mt-1 block w-full text-xs text-slate-300 file:mr-3 file:rounded-lg file:border-0 file:bg-slate-700 file:px-3 file:py-1.5 file:text-white" />
        </label>

        <div className="p-3 rounded-xl border border-slate-700 space-y-2">
          <div className="text-xs text-slate-300 font-semibold">Accuracy checkpoints (optional)</div>
          <p className="text-[11px] text-slate-500">
            Surveyed points kept out of processing and used only to test accuracy, so the report can state an
            ASPRS accuracy class. The standard asks for at least 30.
          </p>
          <label className="block">
            <span className="text-[11px] text-slate-400">Names of points in the GCP file to hold back as checkpoints (comma separated)</span>
            <input value={checkpointNames} onChange={(e) => setCheckpointNames(e.target.value)} placeholder="CP1, CP2, CP3"
                   disabled={!gcpFile}
                   className="mt-1 w-full rounded-lg bg-slate-950 border border-slate-700 px-3 py-1.5 text-xs text-slate-100 disabled:opacity-40" />
          </label>
          <label className="block">
            <span className="text-[11px] text-slate-400">Or a separate checkpoint file (first line the CRS, then: name x y z per line)</span>
            <input type="file" accept=".txt,.csv" onChange={(e) => setCheckpointFile(e.target.files?.[0] || null)}
                   className="mt-1 block w-full text-xs text-slate-300 file:mr-3 file:rounded-lg file:border-0 file:bg-slate-700 file:px-3 file:py-1.5 file:text-white" />
          </label>
        </div>

        <label className="block">
          <span className="text-xs text-slate-400">Feature quality</span>
          <select value={featureQuality} onChange={(e) => setFeatureQuality(e.target.value)}
                  className="mt-1 w-full rounded-lg bg-slate-950 border border-slate-700 px-3 py-2 text-slate-100">
            <option value="">OpenDroneMap default</option>
            <option value="ultra">Ultra</option>
            <option value="high">High</option>
            <option value="medium">Medium (faster)</option>
            <option value="low">Low (fastest)</option>
          </select>
        </label>

        <button onClick={handleSubmit} disabled={!canUpload || uploadPct !== null}
                className="w-full flex items-center justify-center gap-2 rounded-xl bg-sky-600 hover:bg-sky-500 disabled:opacity-40 px-4 py-2.5 font-semibold text-white">
          {uploadPct !== null ? <Loader2 className="w-4 h-4 animate-spin" /> : <Upload className="w-4 h-4" />}
          {uploadPct !== null ? `Uploading ${uploadPct}%` : 'Upload and process'}
        </button>

        {error && (
          <div className="flex items-start gap-2 p-3 rounded-xl border border-rose-500/40 bg-rose-500/10 text-rose-200 text-xs">
            <AlertTriangle className="w-4 h-4 shrink-0" /> <span>{error}</span>
          </div>
        )}
      </div>

      <div className="space-y-3">
        {tasks.length > 1 && (
          <select value={selectedId || ''} onChange={(e) => setSelectedId(e.target.value)}
                  className="w-full rounded-lg bg-slate-950 border border-slate-700 px-3 py-2 text-slate-100 text-xs">
            {tasks.map((t) => <option key={t.taskId} value={t.taskId}>{t.projectName} ({t.status})</option>)}
          </select>
        )}
        {!selected && <p className="text-xs text-slate-500">No processing runs yet.</p>}
        {selected && (
          <div className="p-4 rounded-xl border border-slate-700 bg-slate-950/50 space-y-3">
            <div className="flex items-center justify-between">
              <div>
                <div className="font-semibold text-slate-100">{selected.projectName}</div>
                <div className="text-[11px] font-mono text-slate-500">{selected.taskId} · {selected.imageCount} photos</div>
              </div>
              {selected.status === 'completed' && <CheckCircle2 className="w-5 h-5 text-emerald-400" />}
              {ACTIVE.has(selected.status) && <Loader2 className="w-5 h-5 text-sky-400 animate-spin" />}
              {(selected.status === 'failed' || selected.status === 'cancelled') && <AlertTriangle className="w-5 h-5 text-rose-400" />}
            </div>
            <div>
              <div className="flex justify-between text-xs text-slate-400">
                <span>{selected.stageLabel}</span>
                <span>{Math.round(selected.progressPercent)}%</span>
              </div>
              <div className="mt-1 h-2 rounded-full bg-slate-800 overflow-hidden">
                <div className="h-full bg-sky-500 transition-all" style={{ width: `${selected.progressPercent}%` }} />
              </div>
              <div className="mt-1 text-[11px] text-slate-500">
                Running for {formatSeconds(selected.elapsedSeconds)}
                {selected.estimatedRemainingSeconds > 0 && `, about ${formatSeconds(selected.estimatedRemainingSeconds)} left (rough guess)`}
              </div>
            </div>
            {selected.errorMessage && <p className="text-xs text-rose-300 break-words">{selected.errorMessage}</p>}
            {selected.warnings?.map((w) => <p key={w} className="text-xs text-amber-300">{w}</p>)}

            {selected.status === 'completed' && (
              <>
                <div className="grid grid-cols-2 gap-2 text-xs text-slate-300">
                  <div>GSD: <b>{selected.achievedGsdCm?.toFixed(2)} cm/px</b></div>
                  <div>Points: <b>{selected.reconstructedPoints?.toLocaleString()}</b></div>
                </div>
                <div className="flex flex-wrap gap-2">
                  {Object.entries(selected.layerUrls || {}).map(([key, url]) => (
                    <button key={key} onClick={() => onApplyTileLayer?.(droneProcessingUrl(url), `${selected.projectName} ${key.toUpperCase()}`, selected.bounds)}
                            className="flex items-center gap-1.5 rounded-lg bg-emerald-600/80 hover:bg-emerald-500 px-3 py-1.5 text-xs text-white">
                      <Layers className="w-3.5 h-3.5" /> Show {key.toUpperCase()} on map
                    </button>
                  ))}
                </div>
                <div className="space-y-1">
                  {ASSETS.filter(([k]) => selected.artifacts?.[k]).map(([k, label]) => (
                    <a key={k} href={droneProcessingUrl(selected.artifacts[k])}
                       className="flex items-center gap-2 text-xs text-sky-300 hover:text-sky-200">
                      <Download className="w-3.5 h-3.5" /> {label}
                    </a>
                  ))}
                </div>
                {(selected.accuracy || selected.checkpointNames?.length > 0) && (
                  <DroneAccuracyPanel key={selected.taskId} task={selected}
                                      onChanged={(fresh) => setTasks((prev) => prev.map((t) => (t.taskId === fresh.taskId ? fresh : t)))} />
                )}
              </>
            )}

            <div className="flex gap-2">
              {ACTIVE.has(selected.status) && (
                <button onClick={() => act(cancelDroneProcessingTask)} className="flex items-center gap-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 px-3 py-1.5 text-xs">
                  <X className="w-3.5 h-3.5" /> Cancel
                </button>
              )}
              {(selected.status === 'failed' || selected.status === 'cancelled') && (
                <button onClick={() => act(restartDroneProcessingTask)} className="flex items-center gap-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 px-3 py-1.5 text-xs">
                  <RotateCcw className="w-3.5 h-3.5" /> Restart
                </button>
              )}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
