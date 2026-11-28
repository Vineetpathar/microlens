import { randomUUID } from 'node:crypto';
import { Body, Controller, Get, Headers, HttpException, HttpStatus, Post } from '@nestjs/common';
import { trace } from '@opentelemetry/api';
import { log } from './tracing';

const tracer = trace.getTracer('gateway');
const ORDERS_URL = process.env.ORDERS_URL ?? 'http://localhost:3001';
const PAYMENTS_URL = process.env.PAYMENTS_URL ?? 'http://localhost:3002';
const INVENTORY_URL = process.env.INVENTORY_URL ?? 'http://localhost:3003';
const AI_SERVICE_URL = process.env.AI_SERVICE_URL ?? 'http://localhost:8000';

// In-memory failure plan, set via POST /inject-failure. Week 1 only —
// Week 2 can move this to Redis so the AI service can read it too.
const failures = new Map<string, string>();

// The only failure modes the downstream services act on. Each service
// checks one exact string (payments: "timeout", inventory: "stale",
// orders: "db-slow"); anything else silently does nothing, so a typo
// used to look like a successful injection while the order completed.
// Unknown target/mode pairs are rejected with 400 instead.
const VALID_FAILURES: Record<string, string> = {
  payments: 'timeout',
  inventory: 'stale',
  orders: 'db-slow',
};

/** Best-effort failure report to the AI service's trace store
 * (POST /traces). The 502 must never wait on it: 1s cap, all errors
 * swallowed. Without this, POST /diagnose {trace_id} alone cannot
 * work — the AI service would have no evidence for the trace. */
async function reportTrace(traceId: string, failingService: string, error: string) {
  try {
    await fetch(`${AI_SERVICE_URL}/traces`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ trace_id: traceId, failing_service: failingService, error }),
      signal: AbortSignal.timeout(1000),
    });
  } catch {
    // Trace store is best-effort; ignore.
  }
}

async function callService(
  url: string,
  traceId: string,
  target: string,
  body: Record<string, unknown>,
): Promise<Record<string, unknown>> {
  const mode = failures.get(target);
  const res = await fetch(url, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'x-trace-id': traceId,
      ...(mode ? { 'x-failure-mode': mode } : {}),
    },
    body: JSON.stringify(body),
    signal: AbortSignal.timeout(8000),
  });
  const data = (await res.json().catch(() => ({}))) as Record<string, unknown>;
  if (!res.ok) {
    throw new HttpException(
      { error: `${target} failed`, failingService: target, status: res.status, traceId, detail: data },
      HttpStatus.BAD_GATEWAY,
    );
  }
  return data;
}

@Controller()
export class AppController {
  @Get('/health')
  health() {
    return { service: 'gateway', status: 'ok' };
  }

  @Post('/inject-failure')
  inject(@Body() body: { target: string; mode: string }) {
    if (!body?.target || !body?.mode) {
      throw new HttpException({ error: 'need {target, mode}' }, HttpStatus.BAD_REQUEST);
    }
    const expected = VALID_FAILURES[body.target];
    if (expected === undefined || body.mode !== expected) {
      throw new HttpException(
        {
          error: `unknown failure ${body.target}:${body.mode}`,
          valid: Object.entries(VALID_FAILURES).map(([target, mode]) => ({ target, mode })),
        },
        HttpStatus.BAD_REQUEST,
      );
    }
    failures.set(body.target, body.mode);
    return { injected: { target: body.target, mode: body.mode } };
  }

  @Post('/reset-failure')
  reset() {
    failures.clear();
    return { reset: true };
  }

  @Post('/orders')
  async createOrder(
    @Body() body: { item: string; qty: number; amount: number },
    @Headers('x-trace-id') incomingTraceId?: string,
  ) {
    const traceId = incomingTraceId ?? randomUUID();
    return tracer.startActiveSpan('gateway.create-order', async (span) => {
      span.setAttribute('trace_id', traceId);
      try {
        log('gateway', traceId, 'order started', { item: body.item, qty: body.qty });
        const order = await callService(`${ORDERS_URL}/orders`, traceId, 'orders', body);
        log('gateway', traceId, 'order created', { orderId: order.orderId });
        const payment = await callService(
          `${PAYMENTS_URL}/charge`,
          traceId,
          'payments',
          { orderId: order.orderId, amount: body.amount },
        );
        log('gateway', traceId, 'payment charged', { transactionId: payment.transactionId });
        const reservation = await callService(
          `${INVENTORY_URL}/reserve`,
          traceId,
          'inventory',
          { orderId: order.orderId, item: body.item, qty: body.qty },
        );
        log('gateway', traceId, 'inventory reserved', { stale: reservation.stale ?? false });
        if (reservation.stale === true) {
          // Stale stock is a data-integrity failure, not a success:
          // the order must not complete on a -1 stock count. Surface
          // it as a 502 naming inventory so the demo and the AI
          // service see it like any other downstream failure.
          const error = 'inventory stale stock';
          await reportTrace(traceId, 'inventory', error);
          throw new HttpException(
            { error, failingService: 'inventory', traceId, detail: reservation },
            HttpStatus.BAD_GATEWAY,
          );
        }
        span.setStatus({ code: 1 });
        return { orderId: order.orderId, status: 'completed', traceId };
      } catch (err) {
        if (err instanceof HttpException) {
          const resp = err.getResponse() as Record<string, unknown>;
          // The downstream detail carries the real error ("payments
          // gateway timeout"); resp.error is only "payments failed".
          // The AI service matches runbooks on the error text, so
          // report the specific one — and put it on the span too,
          // because String(err) only gives "HttpException: Http
          // Exception".
          const detail = resp.detail as Record<string, unknown> | undefined;
          const errorText = String(
            (typeof detail?.error === 'string' ? detail.error : undefined) ??
              resp.error ??
              'gateway failed',
          );
          span.setStatus({ code: 2, message: errorText });
          await reportTrace(
            traceId,
            String(resp.failingService ?? 'gateway'),
            errorText,
          );
          throw err;
        }
        span.setStatus({ code: 2, message: String(err) });
        await reportTrace(traceId, 'gateway', 'gateway failed');
        throw new HttpException(
          { error: 'gateway failed', failingService: 'gateway', traceId },
          HttpStatus.BAD_GATEWAY,
        );
      } finally {
        span.end();
      }
    });
  }
}
