import { randomUUID } from 'node:crypto';
import { Body, Controller, Get, Headers, HttpException, Post } from '@nestjs/common';
import { trace } from '@opentelemetry/api';
import { log } from './tracing';

const tracer = trace.getTracer('inventory-service');

@Controller()
export class AppController {
  @Get('/health')
  health() {
    return { service: 'inventory-service', status: 'ok' };
  }

  @Post('/reserve')
  async reserve(
    @Body() body: { orderId: string; item: string; qty: number },
    @Headers('x-trace-id') traceId = randomUUID(),
    @Headers('x-failure-mode') failureMode?: string,
  ) {
    return tracer.startActiveSpan('inventory.reserve', async (span) => {
      span.setAttribute('trace_id', traceId);
      try {
        if (failureMode === 'stale') {
          log('inventory-service', traceId, 'injected stale stock: returning cached stock count', {
            orderId: body.orderId,
            item: body.item,
          });
          // The stale payload is the symptom, but the span must say
          // the data was bad — otherwise the trace shows a healthy
          // span for a failed order and the AI service cannot cite
          // any evidence for it.
          span.setStatus({ code: 2, message: 'stale stock: -1' });
          return { status: 'reserved', stale: true, stock: -1, traceId };
        }
        log('inventory-service', traceId, 'stock reserved', { orderId: body.orderId, item: body.item, qty: body.qty });
        span.setStatus({ code: 1 });
        return { status: 'reserved', stale: false, stock: 42, traceId };
      } catch (err) {
        // The response body carries the real error ("payments gateway
        // timeout"); String(err) only gives "HttpException: Http
        // Exception", which is useless as trace evidence.
        const resp = err instanceof HttpException ? err.getResponse() : null;
        const message =
          typeof resp === 'object' && resp !== null && 'error' in resp
            ? String((resp as Record<string, unknown>).error)
            : String(err);
        span.setStatus({ code: 2, message });
        throw err;
      } finally {
        span.end();
      }
    });
  }
}
