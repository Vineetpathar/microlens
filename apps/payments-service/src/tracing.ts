import { appendFileSync, mkdirSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { ExportResultCode } from '@opentelemetry/core';
import {
  BatchSpanProcessor,
  ConsoleSpanExporter,
  SimpleSpanProcessor,
  type SpanExporter,
  type ReadableSpan,
} from '@opentelemetry/sdk-trace-base';
import { NodeSDK } from '@opentelemetry/sdk-node';

/**
 * File span exporter: writes every finished span as one JSON line to
 * the shared span log (default `<starter>/data/spans.jsonl`, override
 * with MICROLENS_SPAN_LOG). The AI service reads this file back when
 * it diagnoses a trace by trace_id alone — that is the trace store.
 *
 * Each line carries the `trace_id` *attribute* our gateway generates
 * (not OpenTelemetry's own trace id — the services do not propagate
 * OTel context across HTTP calls, so the attribute is the correlation
 * key). Lines are appended synchronously: the exporter runs on a
 * SimpleSpanProcessor so a span is in the file before the HTTP
 * response that ended it is sent — the demo diagnoses a live failure
 * the moment the gateway returns its 502.
 *
 * A corrupt or unwritable log must never break a request: export
 * failures are swallowed and reported as FAILED, nothing throws.
 */
class FileSpanExporter implements SpanExporter {
  constructor(
    private readonly file: string,
    private readonly serviceName: string,
  ) {
    mkdirSync(dirname(file), { recursive: true });
  }

  export(
    spans: ReadableSpan[],
    resultCallback: (result: { code: ExportResultCode }) => void,
  ): void {
    try {
      for (const span of spans) {
        const attrs = span.attributes as Record<string, unknown>;
        const traceId =
          typeof attrs['trace_id'] === 'string' ? attrs['trace_id'] : '';
        if (!traceId) continue;
        const durationMs = Math.round(
          (span.duration[0] * 1e9 + span.duration[1]) / 1e6,
        );
        const line = JSON.stringify({
          trace_id: traceId,
          span_id: span.spanContext().spanId,
          service: this.serviceName,
          name: span.name,
          status: span.status.code === 2 ? 'error' : 'ok',
          duration_ms: durationMs,
          error: span.status.message ?? null,
        });
        appendFileSync(this.file, line + '\n');
      }
      resultCallback({ code: ExportResultCode.SUCCESS });
    } catch {
      resultCallback({ code: ExportResultCode.FAILED });
    }
  }

  async shutdown(): Promise<void> {}
  async forceFlush(): Promise<void> {}
}

/** Start OpenTelemetry: console spans (human-readable) + file spans (trace store). */
export function initTracing(serviceName: string): NodeSDK {
  const spanLog =
    process.env.MICROLENS_SPAN_LOG ??
    join(process.cwd(), 'data', 'spans.jsonl');
  const processors = [
    new BatchSpanProcessor(new ConsoleSpanExporter()),
    new SimpleSpanProcessor(new FileSpanExporter(spanLog, serviceName)),
  ];
  const sdk = new NodeSDK({
    serviceName,
    spanProcessors: processors,
  });
  sdk.start();
  return sdk;
}

export function log(service: string, traceId: string, msg: string, extra: Record<string, unknown> = {}) {
  console.log(JSON.stringify({ level: 'info', service, traceId, msg, ...extra }));
}
