// 抖音 a_bogus 签名器（Node 侧）
// 用 MediaCrawler 的 libs/douyin.js（已复制到 vendor/mc/douyin.js）
// 入参（stdin JSON）：{ "qs": "参数串不带问号", "ua": "User-Agent", "kind": "detail|reply|search" }
// 出参（stdout）：__SIGN__{"ok":true,"sig":"..."}
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const JS_PATH = path.join(__dirname, '..', '..', 'vendor', 'mc', 'douyin.js');

function readStdin() {
    return new Promise((resolve) => {
        let buf = '';
        process.stdin.setEncoding('utf8');
        process.stdin.on('data', (c) => { buf += c; });
        process.stdin.on('end', () => resolve(buf));
    });
}

(async function main() {
    let out = { ok: false };
    try {
        const raw = (await readStdin() || '').trim();
        const p = raw ? JSON.parse(raw) : {};
        const qs = p.qs || '';
        const ua = p.ua || '';
        const kind = p.kind || 'detail';

        const code = fs.readFileSync(JS_PATH, 'utf8');
        const sandbox = {};
        const ctx = vm.createContext(sandbox);
        vm.runInContext(code, ctx, { filename: 'douyin.js' });

        const fn = kind === 'reply' ? 'sign_reply' : 'sign_datail';
        let sig = '';
        try { sig = ctx[fn](qs, ua); } catch (e) { sig = sandbox[fn](qs, ua); }
        out = { ok: !!sig, fn: fn, len: (sig || '').length, sig: sig };
    } catch (e) {
        out = { ok: false, error: String(e && e.stack || e).slice(0, 300) };
    }
    process.stdout.write('\n__SIGN__' + JSON.stringify(out) + '\n');
})();
