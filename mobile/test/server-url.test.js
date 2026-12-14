import test from 'node:test';
import assert from 'node:assert/strict';

import { isLocalHost, parseServerUrl, recentServerLabel } from '../src/server-url.js';

test('normaliza endereços locais HTTP para o painel', () => {
  const url = parseServerUrl('  http://192.168.1.50:8765/  ');
  assert.equal(url.href, 'http://192.168.1.50:8765/');
  assert.equal(isLocalHost('autorip.local'), true);
  assert.equal(isLocalHost('autorip'), true);
  assert.equal(isLocalHost('169.254.10.20'), true);
});

test('aceita loopback, rede privada e IPv6 local', () => {
  for (const value of [
    'http://127.0.0.1:8765',
    'http://10.0.0.8:8765',
    'http://172.16.0.8:8765',
    'http://192.168.1.50:8765',
    'http://[::1]:8765',
    'http://[fd00::10]:8765',
    'http://[fe80::10]:8765',
    'http://[::ffff:c0a8:102]:8765',
    'http://[::ffff:7f00:1]:8765',
  ]) {
    assert.doesNotThrow(() => parseServerUrl(value), value);
  }
});

test('exige HTTPS para hosts públicos e redes compartilhadas', () => {
  for (const value of [
    'http://198.51.100.20:8765',
    'http://autorip.example.com:8765',
    'http://100.64.0.1:8765',
    'http://[::ffff:c633:6414]:8765',
    'http://[2001:4860:4860::8888]:8765',
  ]) {
    assert.throws(() => parseServerUrl(value), { message: 'insecure-remote' }, value);
  }
  assert.doesNotThrow(() => parseServerUrl('https://rip.example.com'));
});

test('reconhece IPv4-mapeado-em-IPv6 sem confiar em mapeamentos públicos', () => {
  assert.equal(isLocalHost('::ffff:c0a8:102'), true);
  assert.equal(isLocalHost('::ffff:7f00:1'), true);
  assert.equal(isLocalHost('::ffff:c633:6414'), false);
  assert.equal(isLocalHost('::ffff:6440:1'), false); // 100.64.0.1, compartilhado
  assert.equal(isLocalHost('2001:4860:4860::8888'), false);
});

test('rejeita credenciais, query, fragmento e schemes não HTTP', () => {
  for (const value of [
    'http://user:pass@192.168.1.50:8765',
    'http://192.168.1.50:8765/?token=x',
    'http://192.168.1.50:8765/#painel',
    'ftp://192.168.1.50:8765',
    'não é um servidor',
  ]) {
    assert.throws(() => parseServerUrl(value), value);
  }
});

test('rejeita porta zero, que não identifica um listener do painel', () => {
  for (const value of [
    'http://192.168.1.50:0',
    'https://rip.example.com:0',
    'http://[::1]:0',
  ]) {
    assert.throws(() => parseServerUrl(value), { message: 'invalid-url' }, value);
  }
  assert.doesNotThrow(() => parseServerUrl('http://192.168.1.50:8765'));
});

test('nome acessível dos endereços recentes anuncia a ação e o destino', () => {
  assert.equal(recentServerLabel('  http://192.168.1.50:8765/  '),
    'Conectar ao servidor http://192.168.1.50:8765/');
  assert.equal(recentServerLabel(null), 'Conectar ao servidor');
});
