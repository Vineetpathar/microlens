import { randomUUID } from 'node:crypto';
import { Body, Controller, Get, Headers, HttpException, HttpStatus, Post } from '@nestjs/common';
import { trace } from '@opentelemetry/api';
import { log } from './tracing';

const tracer = trace.getTracer('payments-service');
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

@Controller()
export class AppController {
  @Get('/health')
  health() {
    return { service: 'payments-service', status: 'ok' };
  }

  @Post('/charge')
  async charge(
    @Body() body: { orderId: string; amount: number },
    @Headers('x-trace-id') traceId = randomUUID(),
    @Headers('x-failure-mode') failureMode?: string,
  ) {
    return tracer.startActiveSpan('payments.charge', async (span) => {
      span.setAttribute('trace_id', traceId);
      try {
        if (failureMode === 'timeout') {
          log('payments-service', traceId, 'injected timeout: hanging like a dead payment gateway', {
            orderId: body.orderId,
          });
          await sleep(6000);
          throw new HttpException({ error: 'payments gateway timeout', traceId }, HttpStatus.GATEWAY_TIMEOUT);
        }
        const transactionId = `txn_${randomUUID().slice(0, 8)}`;
        log('payments-service', traceId, 'payment charged', { orderId: body.orderId, transactionId, amount: body.amount });
        span.setStatus({ code: 1 });
        return { transactionId, status: 'charged', traceId };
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
