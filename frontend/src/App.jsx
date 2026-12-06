import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { api, ApiError, sendJson } from './api.js';

const DIRECTIONS = ['N', 'E', 'S', 'W'];
const VEHICLE_TYPES = ['TRUCK', 'FORKLIFT', 'EMPLOYEE_VEHICLE', 'EMERGENCY'];
const EVENT_TYPES = [
  'JUNCTION_CREATED', 'VEHICLE_ARRIVED', 'VEHICLE_CLEARED',
  'DUPLICATE_EVENT_IGNORED', 'STALE_EVENT_IGNORED', 'PHASE_CHANGED',
  'MODE_CHANGED', 'COMMAND_ACCEPTED', 'COMMAND_REJECTED', 'EMERGENCY_PREEMPTION',
  'MANUAL_EXPIRED', 'MANUAL_CANCELLED_BY_EMERGENCY', 'CONTROLLER_COMMAND_SENT',
  'CONTROLLER_ACK', 'CONTROLLER_NACK', 'CONTROLLER_OFFLINE', 'CONTROLLER_TIMEOUT',
  'LATE_ACK_IGNORED', 'DEGRADED_ENTERED', 'DEGRADED_RECOVERED', 'CRASH_RECOVERY',
  'INVARIANT_VIOLATION',
];

function makeId(prefix) {
  return `${prefix}-${crypto.randomUUID()}`;
}

function ErrorBanner({ error, stale }) {
  if (!error) return null;
  const offline = error.code === 'BACKEND_OFFLINE' || error.status === 0;
  return (
    <div className={`banner ${offline ? 'banner-error' : 'banner-warning'}`} role="alert">
      <strong>{offline ? 'Backend offline' : 'Command not completed'}</strong>
      <span>{error.message}</span>
      {stale && <span className="stale-label">Showing stale data</span>}
    </div>
  );
}

function SignalLamp({ desired, actual }) {
  const mismatch = desired !== actual;
  return (
    <div className={`lamp-pair ${mismatch ? 'mismatch' : ''}`} title={`Desired ${desired}; actual ${actual || 'unknown'}`}>
      <span className={`lamp desired ${String(desired).toLowerCase()}`} />
      <span className={`lamp actual ${String(actual).toLowerCase()}`} />
    </div>
  );
}

function Intersection({ snapshot }) {
  if (!snapshot) return <div className="intersection loading">Loading junction…</div>;
  const axisScore = snapshot.scores || {};
  return (
    <section className="card intersection-card">
      <div className="section-heading">
        <div><p className="eyebrow">LIVE INTERSECTION</p><h2>{snapshot.name || snapshot.id}</h2></div>
        <span className={`mode-badge mode-${snapshot.mode?.toLowerCase()}`}>{snapshot.mode}</span>
      </div>
      <div className="intersection">
        {DIRECTIONS.map((direction) => {
          const queue = snapshot.queues?.[direction] || {};
          return (
            <div className={`approach approach-${direction.toLowerCase()}`} key={direction}>
              <span className="direction-label">{direction}</span>
              <SignalLamp
                desired={snapshot.desired_signals?.[direction]}
                actual={snapshot.actual_signals?.[direction]}
              />
              <span className="queue-count">Q:{queue.count ?? 0}</span>
              <small>{queue.top_priority || 'No traffic'}</small>
            </div>
          );
        })}
        <div className="junction-center">
          <strong>{snapshot.phase}</strong>
          <span>NS {Number(axisScore.NS || 0).toFixed(1)} · EW {Number(axisScore.EW || 0).toFixed(1)}</span>
          {snapshot.signals_diverged && <b>Signal mismatch</b>}
        </div>
      </div>
      <div className="signal-legend">
        <span><i className="legend-ring" /> commanded</span><span><i className="legend-dot" /> controller-confirmed</span>
      </div>
    </section>
  );
}

function ControlPanel({ snapshot, junctionId, onAction, busy }) {
  const [direction, setDirection] = useState('N');
  const [vehicleType, setVehicleType] = useState('TRUCK');
  const [operatorId, setOperatorId] = useState('operator-1');
  const [duration, setDuration] = useState(60);
  const [controllerFeedback, setControllerFeedback] = useState('');
  const locked = !snapshot || ['DEGRADED', 'EMERGENCY'].includes(snapshot.mode);
  const simulatorResponse = snapshot?.controller?.sim_response || 'ACK';
  const simulatorDelay = snapshot?.controller?.sim_delay_ms ?? 200;
  const arrivals = snapshot?.vehicles_present || [];
  const manualDisabledReason = snapshot?.mode === 'EMERGENCY'
    ? 'Manual control is unavailable during an emergency.'
    : snapshot?.mode === 'DEGRADED'
      ? 'Request recovery before manual control.'
      : '';

  const submitTelemetry = (eventType, vehicle) => {
    const sequence = (vehicle.sequence_no || 0) + 1;
    onAction(sendJson('/telemetry/events', {
      event_id: makeId('event'),
      junction_id: junctionId,
      event_type: eventType,
      vehicle_id: vehicle.vehicle_id,
      vehicle_type: vehicle.vehicle_type,
      direction: vehicle.direction,
      sequence_no: sequence,
      timestamp: new Date().toISOString(),
    }));
  };

  const arrive = () => {
    const vehicle = {
      vehicle_id: makeId('vehicle'),
      vehicle_type: vehicleType,
      direction,
      sequence_no: 0,
    };
    submitTelemetry('VEHICLE_ARRIVED', vehicle);
  };

  const clearVehicle = (vehicle) => {
    const lastSeq = snapshot.vehicles_present.find((item) => item.vehicle_id === vehicle.vehicle_id)?.sequence_no || 1;
    onAction(sendJson('/telemetry/events', {
      event_id: makeId('event'),
      junction_id: junctionId,
      event_type: 'VEHICLE_CLEARED',
      vehicle_id: vehicle.vehicle_id,
      vehicle_type: vehicle.vehicle_type,
      direction: vehicle.direction,
      sequence_no: lastSeq + 1,
      timestamp: new Date().toISOString(),
    }));
  };

  const setControllerResponse = async (response, delayMs = 200) => {
    const result = await onAction(sendJson('/controller/ack', {
      junction_id: junctionId,
      response,
      delay_ms: delayMs,
    }));
    if (!result) return;
    const label = response === 'DELAYED_ACK' ? `Delayed ACK (${delayMs} ms)` : response;
    setControllerFeedback(
      `${label} selected. ${
        result.resolved_pending
          ? 'The pending command was updated.'
          : 'This setting will apply to the next controller command.'
      }`,
    );
  };

  return (
    <section className="card control-card">
      <div className="section-heading"><div><p className="eyebrow">SIMULATION & CONTROL</p><h2>Operator panel</h2></div></div>
      <div className="control-group">
        <h3>Vehicle telemetry</h3>
        <div className="inline-fields">
          <label>Direction<select value={direction} onChange={(event) => setDirection(event.target.value)}>{DIRECTIONS.map((item) => <option key={item}>{item}</option>)}</select></label>
          <label>Type<select value={vehicleType} onChange={(event) => setVehicleType(event.target.value)}>{VEHICLE_TYPES.map((item) => <option key={item}>{item}</option>)}</select></label>
          <button onClick={arrive} disabled={busy || !junctionId}>Arrive</button>
        </div>
        <div className="vehicle-list">
          {arrivals.map((vehicle) => (
            <div className="vehicle-row" key={vehicle.vehicle_id}>
              <span><b>{vehicle.vehicle_type}</b> {vehicle.vehicle_id.slice(0, 18)} · {vehicle.direction}</span>
              <button className="button-quiet" onClick={() => clearVehicle(vehicle)} disabled={busy}>Clear</button>
            </div>
          ))}
          {!arrivals.length && <p className="muted">No present vehicles.</p>}
        </div>
      </div>
      <div className="control-group">
        <h3>Manual override</h3>
        {manualDisabledReason && <p className="hint" title={manualDisabledReason}>{manualDisabledReason}</p>}
        <div className="inline-fields">
          <label>Direction<select value={direction} onChange={(event) => setDirection(event.target.value)}>{DIRECTIONS.map((item) => <option key={item}>{item}</option>)}</select></label>
          <label>Operator<input value={operatorId} maxLength="128" onChange={(event) => setOperatorId(event.target.value)} /></label>
          <label>Seconds<input type="number" min="1" max="300" value={duration} onChange={(event) => setDuration(Number(event.target.value))} /></label>
        </div>
        <div className="button-row">
          <button disabled={busy || locked} title={manualDisabledReason} onClick={() => onAction(sendJson(`/junctions/${junctionId}/commands`, {
            command_type: 'MANUAL_GREEN_REQUEST', direction, operator_id: operatorId, duration_seconds: duration,
          }))}>Request green</button>
          <button className="button-secondary" disabled={busy || !junctionId} onClick={() => onAction(sendJson(`/junctions/${junctionId}/commands`, {
            command_type: 'RETURN_TO_AUTOMATIC', operator_id: operatorId,
          }))}>{snapshot?.mode === 'DEGRADED' ? 'Recover to automatic' : 'Return to automatic'}</button>
        </div>
      </div>
      <div className="control-group">
        <h3>Controller simulator</h3>
        <p className="simulator-status" role="status" aria-live="polite">
          Active response: <strong>{simulatorResponse === 'DELAYED_ACK' ? `DELAYED ACK (${simulatorDelay} ms)` : simulatorResponse}</strong>
          {controllerFeedback && <span>{controllerFeedback}</span>}
        </p>
        <div className="button-row wrap">
          {['ACK', 'NACK', 'OFFLINE'].map((response) => (
            <button
              key={response}
              className={`button-secondary ${simulatorResponse === response ? 'controller-selected' : ''}`}
              aria-pressed={simulatorResponse === response}
              disabled={busy}
              onClick={() => setControllerResponse(response)}
            >{response}</button>
          ))}
          {[1000, 5000].map((delayMs) => {
            const selected = simulatorResponse === 'DELAYED_ACK' && simulatorDelay === delayMs;
            return (
              <button
                key={delayMs}
                className={`button-secondary ${selected ? 'controller-selected' : ''}`}
                aria-pressed={selected}
                disabled={busy}
                onClick={() => setControllerResponse('DELAYED_ACK', delayMs)}
              >ACK {delayMs / 1000}s</button>
            );
          })}
        </div>
      </div>
    </section>
  );
}

function AuditLog({ junctionId, onError }) {
  const [filters, setFilters] = useState({ event_type: '', direction: '', mode: '' });
  const [applied, setApplied] = useState(filters);
  const [history, setHistory] = useState([]);
  useEffect(() => {
    if (!junctionId) return undefined;
    let active = true;
    const load = async () => {
      try {
        const query = new URLSearchParams({ limit: '100' });
        Object.entries(applied).forEach(([key, value]) => value && query.set(key, value));
        const result = await api(`/junctions/${junctionId}/history?${query}`);
        if (active) setHistory(result.items);
      } catch (error) {
        if (active) onError(error);
      }
    };
    load();
    const timer = setInterval(load, 2000);
    return () => { active = false; clearInterval(timer); };
  }, [junctionId, applied, onError]);

  return (
    <section className="card history-card">
      <div className="section-heading"><div><p className="eyebrow">EVENT HISTORY</p><h2>Audit log</h2></div></div>
      <form className="filters" onSubmit={(event) => { event.preventDefault(); setApplied(filters); }}>
        <label>Event<select value={filters.event_type} onChange={(event) => setFilters({ ...filters, event_type: event.target.value })}><option value="">All events</option>{EVENT_TYPES.map((type) => <option key={type}>{type}</option>)}</select></label>
        <label>Direction<select value={filters.direction} onChange={(event) => setFilters({ ...filters, direction: event.target.value })}><option value="">All directions</option>{DIRECTIONS.map((item) => <option key={item}>{item}</option>)}</select></label>
        <label>Mode<select value={filters.mode} onChange={(event) => setFilters({ ...filters, mode: event.target.value })}><option value="">All modes</option>{['AUTOMATIC', 'MANUAL', 'EMERGENCY', 'DEGRADED'].map((item) => <option key={item}>{item}</option>)}</select></label>
        <button>Apply</button>
      </form>
      <div className="table-scroll">
        <table><thead><tr><th>Time</th><th>Event</th><th>Direction</th><th>Mode</th><th>Actor</th><th>Details</th></tr></thead>
          <tbody>{history.map((item) => <tr key={item.id}>
            <td>{new Date(item.ts).toLocaleTimeString()}</td><td><span className="event-pill">{item.event_type}</span></td>
            <td>{item.direction || '—'}</td><td>{item.mode}</td><td>{item.actor}</td>
            <td className="details-cell">{JSON.stringify(item.details)}</td>
          </tr>)}
          {!history.length && <tr><td className="empty-table" colSpan="6">No matching events.</td></tr>}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function CreateJunction({ onCreate, busy }) {
  const [open, setOpen] = useState(false);
  const [id, setId] = useState('');
  const [name, setName] = useState('');
  if (!open) return <button className="button-secondary" onClick={() => setOpen(true)}>+ New junction</button>;
  return (
    <form className="create-junction" onSubmit={async (event) => {
      event.preventDefault();
      if (await onCreate({ id, name })) {
        setOpen(false);
        setId('');
        setName('');
      }
    }}>
      <label>Junction ID
        <input aria-label="Junction ID" placeholder="junction-b" pattern="[a-zA-Z0-9][a-zA-Z0-9_-]*" maxLength="64" required value={id} onChange={(event) => setId(event.target.value)} />
      </label>
      <label>Junction name
        <input aria-label="Junction name" placeholder="Junction B" maxLength="128" required value={name} onChange={(event) => setName(event.target.value)} />
      </label>
      <button disabled={busy}>Create</button>
      <button type="button" className="button-quiet" onClick={() => setOpen(false)}>Cancel</button>
    </form>
  );
}

function StressTest({ junctionId, onError, disabled }) {
  const [running, setRunning] = useState(false);
  const [result, setResult] = useState(null);
  const run = async () => {
    setRunning(true);
    setResult(null);
    const event = {
      event_id: makeId('stress'),
      junction_id: junctionId,
      event_type: 'VEHICLE_ARRIVED',
      vehicle_id: makeId('truck'),
      vehicle_type: 'TRUCK',
      direction: 'N',
      sequence_no: 1,
      timestamp: new Date().toISOString(),
    };
    const requests = [
      () => sendJson('/telemetry/events', event),
      () => sendJson('/telemetry/events', { ...event, event_id: makeId('stress'), vehicle_id: makeId('ambulance'), vehicle_type: 'EMERGENCY', direction: 'E' }),
      () => sendJson(`/junctions/${junctionId}/commands`, { command_type: 'MANUAL_GREEN_REQUEST', direction: 'S', operator_id: 'stress-operator' }),
      () => sendJson('/telemetry/events', { ...event, event_id: makeId('stress'), vehicle_id: makeId('forklift'), vehicle_type: 'FORKLIFT', direction: 'W' }),
      () => sendJson('/telemetry/events', event),
    ];
    try {
      const responses = await Promise.all(requests.map((request) => request().catch((error) => ({
        status: 'REJECTED',
        code: error.code || 'REQUEST_FAILED',
        message: error.message,
      }))));
      setResult(responses);
    } catch (error) {
      onError(error);
    } finally {
      setRunning(false);
    }
  };
  return (
    <section className="stress-row">
      <button className="stress-button" disabled={disabled || running} onClick={run}>{running ? 'Running concurrent test…' : '⚡ Concurrent stress test'}</button>
      {result && <div className="stress-result">{result.map((item, index) => <span key={index}>{item.status || (item.accepted ? 'COMMAND OK' : `REJECTED ${item.code || ''}`)}</span>)}</div>}
    </section>
  );
}

export default function App() {
  const [junctions, setJunctions] = useState([]);
  const [junctionId, setJunctionId] = useState('');
  const [snapshot, setSnapshot] = useState(null);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  const [stale, setStale] = useState(false);
  const [clock, setClock] = useState(Date.now());
  const sequenceRef = useRef({});
  const reportError = useCallback((value) => {
    if (value instanceof ApiError) setError(value);
    else setError(new ApiError(0, 'BACKEND_OFFLINE', 'Backend unavailable. Retrying…'));
  }, []);

  useEffect(() => {
    let active = true;
    const load = async () => {
      try {
        const list = await api('/junctions');
        if (!active) return;
        setJunctions(list);
        setStale(false);
        if (!junctionId && list.length) setJunctionId(list[0].id);
      } catch (value) {
        if (active) { reportError(value); setStale(junctions.length > 0); }
      }
    };
    load();
    const timer = setInterval(load, 1000);
    return () => { active = false; clearInterval(timer); };
  }, [junctionId, junctions.length, reportError]);

  useEffect(() => {
    if (!junctionId) { setSnapshot(null); return undefined; }
    let active = true;
    const load = async () => {
      try {
        const value = await api(`/junctions/${junctionId}`);
        if (active) { setSnapshot(value); setError(null); setStale(false); }
      } catch (problem) {
        if (active) { reportError(problem); setStale(Boolean(snapshot)); }
      }
    };
    load();
    const timer = setInterval(load, 1000);
    return () => { active = false; clearInterval(timer); };
  }, [junctionId, reportError]);

  useEffect(() => {
    const timer = setInterval(() => setClock(Date.now()), 250);
    return () => clearInterval(timer);
  }, []);

  const phaseRemaining = useMemo(() => {
    if (!snapshot?.phase_deadline) return null;
    const serverOffset = new Date(snapshot.server_time).getTime() - Date.now();
    return Math.max(0, (new Date(snapshot.phase_deadline).getTime() - (clock + serverOffset)) / 1000);
  }, [snapshot, clock]);

  const perform = async (promise) => {
    setBusy(true);
    try {
      const result = await promise;
      setError(null);
      const next = junctionId ? await api(`/junctions/${junctionId}`) : null;
      if (next) setSnapshot(next);
      return result;
    } catch (problem) {
      reportError(problem);
      return null;
    } finally {
      setBusy(false);
    }
  };

  const createJunction = async (body) => {
    setBusy(true);
    try {
      const created = await sendJson('/junctions', body);
      setJunctions((items) => [...items, { id: body.id, name: body.name }]);
      setJunctionId(created.id);
      setSnapshot(created);
      setError(null);
      return true;
    } catch (problem) { reportError(problem); }
    finally { setBusy(false); }
    return false;
  };

  const transition = ['YELLOW_NS', 'YELLOW_EW', 'ALL_RED'].includes(snapshot?.phase)
    || snapshot?.phase_status === 'PENDING_ACK';

  return (
    <main className="app-shell">
      <header className="topbar">
        <a className="brand-mark" href="/" aria-label="Factory Floor Interlock home"><span>FF</span></a>
        <div className="brand-copy"><strong>Factory Floor</strong><span>Traffic & Bay Interlock</span></div>
        <div className="system-state"><i className={snapshot?.controller?.status === 'ONLINE' ? 'online' : 'offline'} />{snapshot?.controller?.status || 'CONNECTING'}</div>
      </header>
      <div className="page-content">
        <ErrorBanner error={error} stale={stale} />
        <section className="junction-toolbar card">
          <label>Junction
            <select value={junctionId} onChange={(event) => setJunctionId(event.target.value)}>
              {junctions.map((junction) => <option key={junction.id} value={junction.id}>{junction.name}</option>)}
            </select>
          </label>
          <CreateJunction onCreate={createJunction} busy={busy} />
          {snapshot && <div className="phase-summary">
            <span>PHASE <b>{snapshot.phase}</b></span>
            <span>{transition ? 'TRANSITION IN PROGRESS' : 'SIGNALS STABLE'}</span>
            {phaseRemaining !== null && <span>Ends in <b>{phaseRemaining.toFixed(1)} s</b></span>}
          </div>}
        </section>
        {!snapshot && !error && <div className="loading-panel card">Connecting to the interlock service…</div>}
        {snapshot && <>
          <div className="main-grid">
            <Intersection snapshot={snapshot} />
            <ControlPanel snapshot={snapshot} junctionId={junctionId} onAction={perform} busy={busy} />
          </div>
          <StressTest junctionId={junctionId} onError={reportError} disabled={busy} />
          <AuditLog junctionId={junctionId} onError={reportError} />
        </>}
        <footer>Simulation only · Server time {snapshot ? new Date(snapshot.server_time).toLocaleTimeString() : '—'} · Version {snapshot?.version ?? '—'}</footer>
      </div>
    </main>
  );
}
