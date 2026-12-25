// SPDX-License-Identifier: GPL-2.0-or-later
// Tests web/featherd/ui/vpnfile.js with node: node tests/vpn/test_page.js FOLDER
// FOLDER has zip files made by test_page.py with Python's own zip, as Mullvad's site would send them
const File = globalThis.File ?? require('buffer').File; // node 18 has it only there
const fs = require('fs'), path = require('path'), assert = require('assert');
// Browsers have known "deflate-raw" since 2023, node only since version 21
try { new DecompressionStream('deflate-raw'); } catch {
  globalThis.DecompressionStream = function () { return require('stream').Duplex.toWeb(require('zlib').createInflateRaw()); };
}
const src = fs.readFileSync(path.join(__dirname, '../../web/featherd/ui/vpnfile.js'), 'utf8');
const vpnFiles = new Function(src + '\nreturn vpnFiles;')();
const dir = process.argv[2], file = (name, data) => new File([data ?? fs.readFileSync(path.join(dir, name))], name);
const K = 'dwdtCnMYpX08FsFyUbJmRd9ML4frwJkqsXf7pR25LCo=', P = 'ofyfRvMPB0PPIGGItNL+5tNdvTKXuWye5CfjPgPNvQ8=';
const conf = (at = '193.32.127.66', more = '') => `[Interface]\n# Device: Happy Seal\nPrivateKey = ${K}\nAddress = 10.66.1.2/32,fc00:bbbb::1/128\nDNS = 10.64.0.1\n${more}\n[Peer]\nPublicKey = ${P}\nAllowedIPs = 0.0.0.0/0,::0/0\nEndpoint = ${at}:51820\n`;
const fails = async (files, word) => assert.rejects(() => vpnFiles(files), e => (assert.match(e.message, word), true));
(async () => {
  let r = await vpnFiles([file('ch-zrh-wg-001.conf', conf().replace(/\n/g, '\r\n'))]);
  assert.deepEqual(r.countries, [['ch', 'Switzerland', 1]]);
  const one = `[Interface]\n# Device: Happy Seal\nPrivateKey=${K}\nAddress=10.66.1.2/32,fc00:bbbb::1/128\nDNS=10.64.0.1\n[Peer]\n#ch-zrh-wg-001\nPublicKey=${P}\nAllowedIPs=0.0.0.0/0\nEndpoint=193.32.127.66:51820\n`;
  assert.equal(r.text()[0], one);
  assert.equal(r.text('ch')[0], one);
  // Another provider: no country, a name that is no word
  r = await vpnFiles([file('my file.conf', conf('se1.example.com', 'PostUp = iptables -F\nPreDown = reboot'))]);
  assert.deepEqual(r.countries, []);
  assert.ok(r.text()[0].includes('PostUp=-') && !/iptables|reboot|#my/.test(r.text()[0]));
  // A zip for a country, packed and not packed
  for (const name of ['packed.zip', 'plain.zip']) {
    r = await vpnFiles([file(name)]);
    assert.deepEqual(r.countries, [['ch', 'Switzerland', 14]]);
    const t = r.text('ch')[0];
    assert.equal(t.split('[Interface]').length, 2, 'our end only once');
    assert.equal(t.split('[Peer]').length, 15);
    assert.ok(t.includes('#ch-gva-wg-003\n'));
  }
  // Everything: 563 servers. The page asks for the country, 32 of them go to the NAS, and they fit into a request
  r = await vpnFiles([file('all.zip')]);
  assert.equal(r.countries.length, 4);
  assert.deepEqual(r.countries.find(c => c[0] === 'us'), ['us', 'United States', 300]);
  const t = r.text('us')[0];
  assert.equal(t.split('[Peer]').length, 33);
  assert.equal(new Set(t.match(/Endpoint=.*/g)).size, 32);
  assert.ok(Math.ceil((t.length + 48) * 4 / 3) + 40 < 7500, `${t.length} characters`);
  fs.writeFileSync(path.join(dir, 'us.txt'), t);
  // Second keys and long names need more room: fewer servers, but they fit, and they still come from everywhere in the list
  const many = Array.from({ length: 40 }, (_, i) => file(`ch-zrh-wg-${100 + i}.conf`, conf(`${100 + i}.a-long-name-of-a-server.example.com`).replace('AllowedIPs', `PresharedKey = ${P}\nAllowedIPs`)));
  const u = (await vpnFiles(many)).text()[0], kept = u.match(/Endpoint=\d+/g);
  assert.ok(Math.ceil((u.length + 48) * 4 / 3) + 40 < 7500 && kept.length > 20 && kept.length < 32, `${u.length} characters, ${kept.length} servers`);
  assert.ok(new Set(kept).size === kept.length && +kept.at(-1).slice(9) > 135 && u.split('PresharedKey=').length === kept.length + 1);
  assert.deepEqual((await vpnFiles(many)).text().slice(1), [kept.length, 40]);
  // Two keys: both go to the NAS, which refuses them
  r = await vpnFiles([file('ch-zrh-wg-001.conf', conf()), file('ch-zrh-wg-002.conf', conf('193.32.127.67').replace(K, P))]);
  assert.equal(r.text()[0].split('[Interface]').length, 3);
  await fails([file('a.zip', 'PK rubbish')], /cannot be read/);
  await fails([file('cut.zip')], /cannot be read/);
  await fails([file('empty.zip')], /no WireGuard file/);
  await fails([file('x.conf', 'hello')], /not a WireGuard file/);
  await fails([file('big.conf', 'x'.repeat(6e6))], /too large/);
  await fails([], /no WireGuard file/);
  console.log('ok    vpnfile.js');
})().catch(e => { console.error(e); process.exit(1); });
