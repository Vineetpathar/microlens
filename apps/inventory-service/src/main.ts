import 'reflect-metadata';
import { NestFactory } from '@nestjs/core';
import { AppModule } from './app.module';
import { initTracing } from './tracing';

async function bootstrap() {
  initTracing('inventory');
  const app = await NestFactory.create(AppModule, { logger: ['error', 'warn', 'log'] });
  const port = Number(process.env.INVENTORY_PORT ?? 3003);
  await app.listen(port);
  console.log(JSON.stringify({ level: 'info', service: 'inventory-service', msg: 'listening', port }));
}
bootstrap();
