import { useState } from 'react'

// MicroLens demo page (React + Vite).
//
// Two honest modes:
//  1. Preset traces — the three checkpoint payloads, with real
//     span IDs. Diagnosis cites those spans at confidence 0.9.
//  2. Live inject — calls the NestJS gateway, injects a failure, places
//     an order, then diagnoses by trace_id alone: the gateway reported
//     the failure to the AI service's trace store, and the services
//     wrote their spans to the shared span log. A live run cites the
//     real error span IDs at confidence 0.9 when spans exist, and
//     falls back to the gateway report (0.75, no spans) when they do
//     not. Nothing is ever invented.
//
// The LLM is used only when a free key is configured (Gemini, then
// NVIDIA NIM, then Groq — see ai-service/app/llm.py); otherwise the
// cause and fix come from the retrieved runbook in seed/incidents.json.

const PRESETS = {
  payments: {
    label: 'Payments timeout',
    payload: {
      trace_id: 'trace-pay-1',
      failing_service: 'payments',
      error: 'payments failed',
      spans: [
        {
          span_id: 'span-pay-1',
          service: 'payments',
          name: 'payments.charge',
          status: 'error',
          duration_ms: 6000,
          error: 'gateway timeout',
        },
      ],
    },
  },
  inventory: {
    label: 'Inventory stale stock',
    payload: {
      trace_id: 'trace-inv-1',
      failing_service: 'inventory',
      error: 'inventory stale',
      spans: [
        {
          span_id: 'span-inv-1',
          service: 'inventory',
          name: 'inventory.reserve',
          status: 'error',
          error: 'stale:true stock -1',
        },
      ],
    },
  },
  orders: {
    label: 'Orders DB slow',
    payload: {
      trace_id: 'trace-ord-1',
      failing_service: 'orders',
      error: 'orders db slow',
      spans: [
        {
          span_id: 'span-ord-1',
          service: 'orders',
          name: 'orders.create',
          status: 'error',
          duration_ms: 3000,
          error: 'db timeout',
        },
      ],
    },
  },
}

const SERVICES = ['gateway', 'orders', 'payments', 'inventory']

export default function App() {
  const [gatewayUrl, setGatewayUrl] = useState('http://localhost:3000')
  const [aiUrl, setAiUrl] = useState('http://localhost:8000')
  const [traceJson, setTraceJson] = useState(
    JSON.stringify(PRESETS.payments.payload, null, 2),
  )
  const [diagnosis, setDiagnosis] = useState(null)
  const [timeline, setTimeline] = useState([])
  const [status, setStatus] = useState(
    'Pick a preset trace, or inject a live failure against the gateway.',
  )
  const [busy, setBusy] = useState(false)

  async function diagnose(payload) {
    const res = await fetch(`${aiUrl.replace(/\/$/, '')}/diagnose`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    })
    if (!res.ok) throw new Error(`AI service returned ${res.status}`)
    return res.json()
  }

  function showTimeline(payload) {
    const spans = payload.spans || []
    setTimeline(
      SERVICES.map((service) => {
        const span = spans.find((s) => s.service === service)
        return {
          service,
          status: span ? span.status : 'no span supplied',
          name: span ? span.name : '—',
          duration_ms: span ? span.duration_ms : null,
          error: span ? span.error : null,
        }
      }),
    )
  }

  async function runPreset(key) {
    const payload = PRESETS[key].payload
    setTraceJson(JSON.stringify(payload, null, 2))
    setBusy(true)
    setStatus(`Diagnosing ${PRESETS[key].label}…`)
    try {
      const d = await diagnose(payload)
      setDiagnosis(d)
      showTimeline(payload)
      setStatus(
        `Diagnosis ready — ${d.failing_service || 'no service named'} ` +
          `at confidence ${d.confidence}.`,
      )
    } catch (e) {
      setStatus(`Could not reach the AI service at ${aiUrl}: ${e.message}`)
    } finally {
      setBusy(false)
    }
  }

  async function runPasted() {
    let payload
    try {
      payload = JSON.parse(traceJson)
    } catch {
      setStatus('That trace JSON does not parse — fix it and try again.')
      return
    }
    setBusy(true)
    setStatus('Diagnosing pasted trace…')
    try {
      const d = await diagnose(payload)
      setDiagnosis(d)
      showTimeline(payload)
      setStatus(
        `Diagnosis ready — ${d.failing_service || 'no service named'} ` +
          `at confidence ${d.confidence}.`,
      )
    } catch (e) {
      setStatus(`Could not reach the AI service at ${aiUrl}: ${e.message}`)
    } finally {
      setBusy(false)
    }
  }

  async function runLive(target) {
    setBusy(true)
    setStatus(`Injecting ${target} failure, then placing an order…`)
    try {
      const base = gatewayUrl.replace(/\/$/, '')
      const inject = await fetch(`${base}/inject-failure`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ target, mode: target === 'payments' ? 'timeout' : target === 'inventory' ? 'stale' : 'db-slow' }),
      })
      if (!inject.ok) throw new Error(`inject-failure returned ${inject.status}`)
      const order = await fetch(`${base}/orders`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ item: 'headphones', qty: 1, amount: 4999 }),
      })
      const body = await order.json()
      await fetch(`${base}/reset-failure`, { method: 'POST' })
      if (order.ok) {
        setStatus(
          `Order unexpectedly succeeded (${body.orderId || 'no orderId'}) — ` +
            'the failure may not have been injected. Check the gateway console.',
        )
        return
      }
      // Trace-store lookup first: the gateway already reported this
      // failure to the AI service, and the services wrote their spans
      // to the shared span log — so POST /diagnose {trace_id} alone
      // is enough, and a live run can now cite real span IDs.
      // If the store has nothing for this trace (AI service was down
      // when the gateway reported), fall back to the gateway 502.
      const payload = {
        trace_id: body.traceId || 'unknown',
        failing_service: body.failingService || target,
        error: body.error || `${target} failed`,
        spans: [],
      }
      setTraceJson(JSON.stringify(payload, null, 2))
      let d = await diagnose({ trace_id: body.traceId || 'unknown' })
      if (!d || !d.failing_service) {
        d = await diagnose(payload)
      }
      setDiagnosis(d)
      // Timeline from the stored trace, so cited span IDs are visible.
      let storedSpans = []
      try {
        const stored = await fetch(
          `${aiUrl.replace(/\/$/, '')}/traces/${body.traceId || 'unknown'}`,
        )
        if (stored.ok) storedSpans = (await stored.json()).spans || []
      } catch {
        // Timeline is a nicety; the diagnosis above already stands.
      }
      showTimeline({ spans: storedSpans })
      setStatus(
        `Live ${target} failure diagnosed from the trace store — ` +
          `evidence: ${d.evidence_span_ids.length ? d.evidence_span_ids.join(', ') : 'gateway report only, no spans cited'}, ` +
          `confidence ${d.confidence}.`,
      )
    } catch (e) {
      setStatus(`Live run failed: ${e.message}. Is the gateway running on ${gatewayUrl}?`)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div style={{ fontFamily: 'system-ui, sans-serif', maxWidth: 860, margin: '0 auto', padding: 24 }}>
      <h1>MicroLens — AI incident copilot</h1>
      <p>
        Three NestJS services take a fake order. Inject a failure, and the
        Python FastAPI + LangGraph service names the failing service, cites
        the trace evidence, and suggests a fix from a past incident.
      </p>

      <section>
        <h2>1. Services</h2>
        <label>
          Gateway:{' '}
          <input value={gatewayUrl} onChange={(e) => setGatewayUrl(e.target.value)} size={28} />
        </label>{' '}
        <label>
          AI service:{' '}
          <input value={aiUrl} onChange={(e) => setAiUrl(e.target.value)} size={28} />
        </label>
      </section>

      <section>
        <h2>2. Inject a live failure</h2>
        {['payments', 'inventory', 'orders'].map((t) => (
          <button key={t} disabled={busy} onClick={() => runLive(t)} style={{ marginRight: 8 }}>
            Inject {t} failure
          </button>
        ))}
        <p>
          Live runs diagnose by trace_id from the trace store — the
          gateway reports the failure and the services log their spans,
          so real span IDs are cited when they exist. If the store has
          nothing for the trace, the page falls back to the gateway 502
          (0.75, no spans cited).
        </p>
      </section>

      <section>
        <h2>3. Or diagnose a preset trace</h2>
        {Object.entries(PRESETS).map(([key, p]) => (
          <button key={key} disabled={busy} onClick={() => runPreset(key)} style={{ marginRight: 8 }}>
            {p.label}
          </button>
        ))}
        <br />
        <br />
        <textarea
          value={traceJson}
          onChange={(e) => setTraceJson(e.target.value)}
          rows={12}
          cols={90}
          style={{ fontFamily: 'monospace' }}
        />
        <br />
        <button disabled={busy} onClick={runPasted}>
          Diagnose this trace
        </button>
      </section>

      <p><strong>Status:</strong> {status}</p>

      {timeline.length > 0 && (
        <section>
          <h2>Timeline</h2>
          <table border="1" cellPadding="6" style={{ borderCollapse: 'collapse' }}>
            <thead>
              <tr><th>Service</th><th>Span</th><th>Status</th><th>Duration</th><th>Error</th></tr>
            </thead>
            <tbody>
              {timeline.map((row) => (
                <tr key={row.service}>
                  <td>{row.service}</td>
                  <td>{row.name}</td>
                  <td>{row.status}</td>
                  <td>{row.duration_ms != null ? `${row.duration_ms} ms` : '—'}</td>
                  <td>{row.error || '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}

      {diagnosis && (
        <section>
          <h2>Diagnosis</h2>
          <p><strong>Failing service:</strong> {diagnosis.failing_service || 'none identified'}</p>
          <p><strong>Confidence:</strong> {diagnosis.confidence}</p>
          <p><strong>Likely cause:</strong> {diagnosis.likely_cause}</p>
          <p><strong>Suggested fix:</strong> {diagnosis.suggested_fix}</p>
          <p>
            <strong>Evidence span IDs:</strong>{' '}
            {diagnosis.evidence_span_ids.length
              ? diagnosis.evidence_span_ids.join(', ')
              : 'none cited — diagnosis is from the gateway report only'}
          </p>
          <p>
            <strong>Retrieved incidents:</strong>{' '}
            {diagnosis.retrieved_incident_ids.join(', ') || 'none'}
          </p>
          <p><strong>LLM used:</strong> {diagnosis.llm_used ? `yes — ${diagnosis.llm_provider || 'unknown provider'}` : 'no — deterministic, grounded in the retrieved runbook'}</p>
          <p><strong>Retrieval:</strong> {diagnosis.retrieval_source || 'keyword'}</p>
          <p><strong>Evidence source:</strong> {diagnosis.evidence_source}</p>
          <p><strong>Trace:</strong> {diagnosis.trace_id}</p>
        </section>
      )}
    </div>
  )
}
