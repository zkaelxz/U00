// User administration + audit log view (api/schemas/admin_users.py), from the generated schema.
import type { components } from '../api/generated/schema'

type Schemas = components['schemas']

// The fields added after the first fixtures stay optional: the page treats a missing one as false,
// no spending and no limit.
type LaterFields = 'has_own_ollama_key' | 'month_paid_spend_usd' | 'month_unpriced_calls' | 'monthly_paid_cap_usd' | 'last_seen_at' | 'daily_job_limit' | 'jobs_today'
export type AdminUser = Omit<Schemas['AdminUser'], LaterFields> & Partial<Pick<Schemas['AdminUser'], LaterFields>>
export type AdminUserList = Omit<Schemas['AdminUserList'], 'users' | 'at_pc_month_paid_spend_usd'>
  & { users: AdminUser[] } & Partial<Pick<Schemas['AdminUserList'], 'at_pc_month_paid_spend_usd'>>
export type AdminAddUserRequest = Schemas['AdminAddUserRequest']
export type AdminDevice = Schemas['AdminDevice']
export type AdminSessionsRevoked = Schemas['AdminSessionsRevoked']
export type AdminUserDeleted = Schemas['AdminUserDeleted']
export type AuditEvent = Schemas['AuditEvent']
export type AuditPage = Schemas['AuditPage']

export interface AuditQuery {
  limit?: number
  before_id?: number | null
  action?: string | null
  user_id?: number | null
}
