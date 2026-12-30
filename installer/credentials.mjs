import { Entry } from '@napi-rs/keyring';

const service = 'Ceratops Claude Relay';

export function readCredential(name) {
  const bytes = new Entry(service, name).getSecret();
  return bytes === null ? null : Buffer.from(bytes).toString('utf8');
}

export function writeCredential(name, value) {
  new Entry(service, name).setSecret(Buffer.from(value, 'utf8'));
}

export function deleteCredential(name) {
  new Entry(service, name).deleteCredential();
}
