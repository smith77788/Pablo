import { table, text, integer } from 'sdk/db';

// Только ключ доставки, без переписки и профилей пользователей.
export const deliveries = table('infragram_deliveries', {
  eventKey: text('event_key').primaryKey(),
  createdAt: integer('created_at').notNull(),
});
