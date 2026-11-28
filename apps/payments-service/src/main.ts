import 'reflect-metadata';
import { NestFactory } from '@nestjs/core';
import { AppModule } from './app.module';
import { initTracing } from './tracing';

async function bootstrap() {
  initTracing('payments');
  const app = await NestFactory.create(AppModule, { logger: ['error', 'warn', 'log'] });
  const port = Number(process.env.PAYMENTS_PORT ?? 3002);
  await app.listen(port);
  console.log(JSON.stringify({ level: 'info', service: 'payments-service', msg: 'listening', port }));
}
bootstrap();
