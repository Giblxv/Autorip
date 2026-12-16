const LOCAL_HTTP_ERROR = 'HTTP sem criptografia só é permitido na rede local. Para acesso externo, use HTTPS.';

function isPrivateIpv4(host) {
  const octets = host.split('.').map(Number);
  if (octets.length !== 4 || octets.some((part, index) => !Number.isInteger(part) || part < 0 || part > 255 || String(part) !== host.split('.')[index])) return false;
  const [first, second] = octets;
  return first === 10 ||
    (first === 172 && second >= 16 && second <= 31) ||
    (first === 192 && second === 168) ||
    first === 127 ||
    (first === 169 && second === 254);
}

function ipv6Bytes(host) {
  const value = host.replace(/^\[|\]$/g, '').toLowerCase();
  if (!value || value.includes('%')) return null;
  const halves = value.split('::');
  if (halves.length > 2) return null;
  const left = halves[0] ? halves[0].split(':') : [];
  const right = halves.length === 2 && halves[1] ? halves[1].split(':') : [];
  const groups = [...left, ...right];
  if (groups.some(group => !/^[0-9a-f]{1,4}$/.test(group))) return null;
  if (halves.length === 1 && groups.length !== 8) return null;
  if (halves.length === 2 && groups.length >= 8) return null;
  const expanded = [...left, ...Array(8 - groups.length).fill('0'), ...right];
  const bytes = [];
  for (const group of expanded) {
    const number = Number.parseInt(group, 16);
    bytes.push(number >> 8, number & 0xff);
  }
  return bytes;
}

function isPrivateIpv6(host) {
  const bytes = ipv6Bytes(host);
  if (!bytes) return false;
  const loopback = bytes.slice(0, 15).every(byte => byte === 0) && bytes[15] === 1;
  // Sistemas podem expor um destino IPv4 como IPv4-mapeado-em-IPv6.
  // Reutilize a allowlist IPv4: o prefixo mapeado também pode conter IP público.
  const mappedIpv4 = bytes.slice(0, 10).every(byte => byte === 0) &&
    bytes[10] === 0xff && bytes[11] === 0xff;
  if (mappedIpv4 && isPrivateIpv4(bytes.slice(12).join('.'))) return true;
  const uniqueLocal = (bytes[0] & 0xfe) === 0xfc;
  const linkLocal = bytes[0] === 0xfe && (bytes[1] & 0xc0) === 0x80;
  return loopback || uniqueLocal || linkLocal;
}

export function isLocalHost(host) {
  const normalized = host.toLowerCase().replace(/^\[|\]$/g, '').replace(/\.$/, '');
  if (normalized === 'localhost' || normalized.endsWith('.local') ||
      (!normalized.includes('.') && !normalized.includes(':'))) return true;
  return isPrivateIpv4(normalized) || isPrivateIpv6(normalized);
}

export function parseServerUrl(value) {
  const text = String(value ?? '').trim();
  if (!text || /[?#]/.test(text)) throw new Error('invalid-url');
  let url;
  try { url = new URL(text); }
  catch { throw new Error('invalid-url'); }
  const scheme = url.protocol.toLowerCase();
  if (!['http:', 'https:'].includes(scheme) || !url.hostname || url.username || url.password || url.search || url.hash) {
    throw new Error('invalid-url');
  }
  // URL normaliza a porta padrão, mas preserva uma porta explícita :0.
  // Porta zero é reservada para listeners efêmeros e não pode alcançar o painel.
  if (/(?:^|:\/\/)[^/?#]*:0+(?:[/?#]|$)/.test(text)) throw new Error('invalid-url');
  if (scheme === 'http:' && !isLocalHost(url.hostname)) throw new Error('insecure-remote');
  return url;
}

export function recentServerLabel(value) {
  const destination = String(value ?? '').trim();
  return destination ? `Conectar ao servidor ${destination}` : 'Conectar ao servidor';
}

export { LOCAL_HTTP_ERROR };
