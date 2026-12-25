// vpnFiles(files): reads the WireGuard files that somebody has chosen or dropped, one, several, or a zip as Mullvad makes it for a
// whole country. All of that happens here in the browser, so the NAS never has to open a zip. Returns
//   countries   [[code, name, how many], ...], empty if the names of the files do not say it
//   text(code)  [text, servers in it, servers in the files]. The text goes to the NAS with "vpn file", sealed: only the lines that
//               describe the tunnel, 32 servers at most, and fewer if they would not fit into one request.
//               With more than one country, the page asks for one first
// Throws an Error with a sentence for the page. Whether a file is any good decides the NAS.
const vpnFiles = async files => {
  const sorry = text => { throw new Error(text); };
  const conf = /\.conf$/i, found = [];
  const unzip = async bytes => {
    const v = new DataView(bytes.buffer), broken = 'This zip cannot be read. Unpack it and drop the files.';
    let end = bytes.length - 22;
    while (end >= 0 && v.getUint32(end, true) !== 0x06054b50) end--;
    if (end < 0) sorry(broken);
    let at = v.getUint32(end + 16, true);
    for (let n = Math.min(v.getUint16(end + 10, true), 3000); n > 0; n--) {
      if (at + 46 > bytes.length || v.getUint32(at, true) !== 0x02014b50) sorry(broken);
      const [method, packed, size] = [v.getUint16(at + 10, true), v.getUint32(at + 20, true), v.getUint32(at + 24, true)];
      const [name, extra, note, from] = [v.getUint16(at + 28, true), v.getUint16(at + 30, true), v.getUint16(at + 32, true), v.getUint32(at + 42, true)];
      const title = new TextDecoder().decode(bytes.subarray(at + 46, at + 46 + name));
      at += 46 + name + extra + note;
      if (!conf.test(title) || size > 65536) continue;
      if (from + 30 > bytes.length || (method !== 0 && method !== 8)) sorry(broken);
      const begin = from + 30 + v.getUint16(from + 26, true) + v.getUint16(from + 28, true), part = new Blob([bytes.subarray(begin, begin + packed)]);
      const open = method ? part.stream().pipeThrough(new DecompressionStream('deflate-raw')) : part.stream();
      found.push([title, await new Response(open).text().catch(() => sorry(broken))]);
    }
  };
  for (const f of files) {
    if (f.size > 5e6) sorry('This file is too large to be one for a VPN.');
    const bytes = new Uint8Array(await f.arrayBuffer());
    if (bytes[0] === 0x50 && bytes[1] === 0x4b) await unzip(bytes);
    else found.push([f.name, new TextDecoder().decode(bytes)]);
  }
  if (!found.length) sorry('There is no WireGuard file in it. Its name ends with .conf.');
  // [the lines about our end, name of the server, the lines about the server]
  const servers = [];
  for (const [title, text] of found) {
    const name = title.split(/[\\/]/).pop().replace(conf, '').slice(0, 40);
    let own = '', peer = null;
    for (const line of text.split(/\r?\n/)) {
      const word = line.trim(), key = word.split('=')[0].trim().toLowerCase();
      if (/^\[peer\]$/i.test(word)) servers.push(peer = ['', /^[\w.-]+$/.test(name) ? name : '', '']);
      else if (peer && /^(publickey|presharedkey|allowedips|endpoint)$/.test(key)) {
        // What is for IPv6 is only in the way
        peer[2] += key === 'allowedips' ? 'AllowedIPs=' + word.slice(word.indexOf('=') + 1).split(',').map(a => a.trim()).filter(a => !a.includes(':')).join() + '\n' : word.replace(/\s*=\s*/, '=') + '\n';
      } else if (/^(privatekey|address|dns|mtu)$/.test(key) || /^# *Device:/.test(word)) own += word.replace(/\s*=\s*/, '=') + '\n';
      else if (/^(pre|post)(up|down)$/.test(key) && !own.includes('PostUp')) own += 'PostUp=-\n'; // the NAS says that it does not run them
    }
    if (!peer) sorry(title + ' is not a WireGuard file.');
    for (const s of servers) s[0] ||= own;
  }
  const code = s => /^([a-z]{2})-[a-z]{3}-/.exec(s[1])?.[1] || '', count = new Map();
  for (const s of servers) if (code(s)) count.set(code(s), (count.get(code(s)) || 0) + 1);
  const land = c => { try { return new Intl.DisplayNames(['en'], { type: 'region' }).of(c.toUpperCase()); } catch { return c; } };
  return {
    countries: [...count].map(([c, n]) => [c, land(c), n]).sort((a, b) => a[1] < b[1] ? -1 : 1),
    text: want => {
      const all = servers.filter(s => !want || code(s) === want);
      // Sealed it is a third longer, and the NAS takes 7500 bytes (common/src/wire.rs). Second keys and long names need more room
      for (let most = Math.min(all.length, 32); ; most--) {
        let last = '', out = '';
        // Some from everywhere in the list, because neighbours often stand in the same place
        for (let i = 0; i < most; i++) {
          const [own, name, peer] = all[Math.floor(i * all.length / most)];
          if (own !== last) out += '[Interface]\n' + (last = own);
          out += '[Peer]\n' + (name && '#' + name + '\n') + peer;
        }
        if (most < 2 || new TextEncoder().encode(out).length <= 5500) return [out, most, all.length];
      }
    },
  };
};
