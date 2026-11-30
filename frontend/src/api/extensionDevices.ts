// Browser-extension device tokens (api/routers/device_token_routes.py). The
// own routes act on the signed-in person's tokens only (the server takes the
// user from the session); the PC-only routes list and revoke anyone's. Writes
// carry the CSRF header through postJson like every other write.
import type {
  AdminDeviceTokenList, DeviceTokenCreated, DeviceTokenDeleted, DeviceTokenList, DeviceTokenRevoked,
} from '../types/extensionDevices'
import { deleteJson, getJson, postJson, type Fetch } from './client'

const OWN = '/api/auth/device-tokens'
const ADMIN = '/api/extension/devices'

export const listMyDeviceTokens = (f?: Fetch) => getJson<DeviceTokenList>(OWN, f)

export const createDeviceToken = (label: string, expiresInDays: number | null, f?: Fetch) =>
  postJson<DeviceTokenCreated>(OWN, { label, expires_in_days: expiresInDays }, f)

export const revokeMyDeviceToken = (id: number, f?: Fetch) =>
  postJson<DeviceTokenRevoked>(`${OWN}/${id}/revoke`, undefined, f)

export const listAllDeviceTokens = (f?: Fetch) => getJson<AdminDeviceTokenList>(ADMIN, f)

/** PC only: the owner adds a device for an admin account (the only admin unless `userId` names one). */
export const createAdminDeviceToken = (label: string, expiresInDays: number | null, f?: Fetch) =>
  postJson<DeviceTokenCreated>(ADMIN, { label, expires_in_days: expiresInDays }, f)

export const revokeAnyDeviceToken = (id: number, f?: Fetch) =>
  postJson<DeviceTokenRevoked>(`${ADMIN}/${id}/revoke`, undefined, f)

export const deleteMyDeviceToken = (id: number, f?: Fetch) =>
  deleteJson<DeviceTokenDeleted>(`${OWN}/${id}`, f)

export const deleteAnyDeviceToken = (id: number, f?: Fetch) =>
  deleteJson<DeviceTokenDeleted>(`${ADMIN}/${id}`, f)
