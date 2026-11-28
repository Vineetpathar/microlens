import 'reflect-metadata';
import { NestFactory } from '@nestjs/core';
import { AppModule } from './app.module';
import { initTracing } from './tracing';

async function bootstrap() {
  initTracing('gateway');
  const app = await NestFactory.create(AppModule, { logger: ['error', 'warn', 'log'] });
  const port = Number(process.env.GATEWAY_PORT ?? 3000);
  await app.listen(port);
  console.log(JSON.stringify({ level: 'info', service: 'gateway', msg: 'listening', port }));
}
bootstrap();
