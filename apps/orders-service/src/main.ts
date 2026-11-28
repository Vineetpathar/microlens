import 'reflect-metadata';
import { NestFactory } from '@nestjs/core';
import { AppModule } from './app.module';
import { initTracing } from './tracing';

async function bootstrap() {
  initTracing('orders');
  const app = await NestFactory.create(AppModule, { logger: ['error', 'warn', 'log'] });
  const port = Number(process.env.ORDERS_PORT ?? 3001);
  await app.listen(port);
  console.log(JSON.stringify({ level: 'info', service: 'orders-service', msg: 'listening', port }));
}
bootstrap();
