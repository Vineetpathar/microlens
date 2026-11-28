import { randomUUID } from 'node:crypto';
import { Body, Controller, Get, Headers, HttpException, HttpStatus, Post } from '@nestjs/common';
import { trace } from '@opentelemetry/api';
import { log } from './tracing';

const tracer = trace.getTracer('orders-service');
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

@Controller()
export class AppController {
  @Get('/health')
  health() {
    return { service: 'orders-service', status: 'ok' };
  }

  @Post('/orders')
  async create(
    @Body() body: { item: string; qty: number },
    @Headers('x-trace-id') traceId = randomUUID(),
    @Headers('x-failure-mode') failureMode?: string,
  ) {
    return tracer.startActiveSpan('orders.create', async (span) => {
      span.setAttribute('trace_id', traceId);
      try {
        if (failureMode === 'db-slow') {
          log('orders-service', traceId, 'injected db-slow: simulating slow DB', { item: body.item });
          await sleep(3000);
          throw new HttpException({ error: 'orders DB timeout', traceId }, HttpStatus.INTERNAL_SERVER_ERROR);
        }
        const orderId = `ord_${randomUUID().slice(0, 8)}`;
        log('orders-service', traceId, 'order created', { orderId, item: body.item, qty: body.qty });
        span.setStatus({ code: 1 });
        return { orderId, status: 'created', traceId };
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
