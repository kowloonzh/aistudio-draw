/**
 * `opencli aistudio-draw draw <prompt> --out <file> [--rt 16:9] [--res 2K] [--ref a.png,b.png]`
 *
 * 在 Google AI Studio 网页（不选 API key，走 Google AI 订阅额度）用
 * Nano Banana Pro（gemini-3-pro-image）文生图或参考图改图，导出原图。
 */
import * as fs from 'node:fs';
import * as path from 'node:path';
import { cli, Strategy } from '@jackwener/opencli/registry';
import { saveBase64ToFile } from '@jackwener/opencli/utils';
import { ArgumentError, CommandExecutionError, EmptyResultError, TimeoutError } from '@jackwener/opencli/errors';

const DEFAULT_MODEL = 'gemini-nano-banana-3'; // Nano Banana 3；旧的 Nano Banana Pro 为 gemini-3-pro-image
const RATIOS = ['Auto', '1:1', '9:16', '16:9', '3:4', '4:3', '3:2', '2:3', '5:4', '4:5', '21:9', '4:1', '1:4', '8:1', '1:8']; // 4:1 之后几种仅 Nano Banana 3 有
const RESOLUTIONS = { 'AUTO': 0, '1K': 1000, '2K': 1900, '4K': 3800, '8K': 7600 }; // 8K、Auto 仅 Nano Banana 3 有；值为判定原图到手的最小长边
const THINKING = ['Minimal', 'Medium', 'High']; // 仅 Nano Banana 3 有
const RUN_BUTTON = 'button.ctrl-enter-submits';
const PROMPT_BOX = 'textarea[aria-label="Enter a prompt"]';

const unwrap = (v) => (typeof v === 'object' && v !== null && 'data' in v ? v.data : v);
const truthy = (v) => { const x = unwrap(v); return x === true || x === 'true'; };
const evalJson = async (page, js) => {
    const v = unwrap(await page.evaluate(js));
    return typeof v === 'string' ? JSON.parse(v) : v;
};

async function waitFor(page, js, seconds, what) {
    for (let i = 0; i < seconds; i += 1) {
        if (truthy(await page.evaluate(js))) return;
        await page.wait(1);
    }
    const where = unwrap(await page.evaluate(`(() => location.href + ' | ' + document.title + ' | ' + document.body.innerText.slice(0, 200).replace(/\\s+/g, ' '))()`));
    throw new CommandExecutionError(`AI Studio: ${what} did not appear (${where})`);
}

// mat-select 只认真实点击：先点开下拉，再给目标选项打标记后点它
async function chooseOption(page, label, value) {
    const READ = `(() => document.querySelector('mat-select[aria-label="${label}"]')?.innerText.trim() || '')()`;
    for (let attempt = 0; attempt < 2; attempt += 1) {
        if (unwrap(await page.evaluate(READ)) === value) return;
        await page.click(`mat-select[aria-label="${label}"]`);
        await waitFor(page, `(() => document.querySelectorAll('mat-option').length > 0)()`, 10, `${label} options`);
        const marked = truthy(await page.evaluate(`(() => {
            document.querySelectorAll('[data-oc-opt]').forEach((x) => x.removeAttribute('data-oc-opt'));
            const o = [...document.querySelectorAll('mat-option')].find((x) => x.innerText.trim() === ${JSON.stringify(value)});
            if (!o) return false;
            o.setAttribute('data-oc-opt', '1');
            return true;
        })()`));
        if (!marked) {
            const opts = unwrap(await page.evaluate(`(() => [...document.querySelectorAll('mat-option')].map((x) => x.innerText.trim()).join(', '))()`));
            throw new ArgumentError(`AI Studio has no ${label} option "${value}" (available: ${opts})`);
        }
        await page.click('mat-option[data-oc-opt="1"]');
        await page.wait(1);
    }
    // 点了选项但下拉框没变：核对失败就报错，别用错的设置画
    const actual = unwrap(await page.evaluate(READ));
    if (actual !== value) throw new CommandExecutionError(`AI Studio ${label} stayed "${actual}" instead of "${value}"`);
}

async function setPrompt(page, text) {
    await page.evaluate(`(() => {
        const t = document.querySelector('${PROMPT_BOX}');
        const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set;
        setter.call(t, ${JSON.stringify(text)});
        t.dispatchEvent(new Event('input', { bubbles: true }));
        t.dispatchEvent(new Event('change', { bubbles: true }));
        return true;
    })()`);
}

const IMAGES_JS = `(() => JSON.stringify([...document.querySelectorAll('img')]
    .filter((i) => i.complete && i.naturalWidth >= 256)
    .map((i) => ({ src: i.currentSrc || i.src, w: i.naturalWidth, h: i.naturalHeight }))))()`;

// 适配器共用一个自动化窗口，只有当前标签页算可见；先把自己的标签页切到前面
async function activateOwnTab(page) {
    try {
        const tabs = await page.tabs();
        if (Array.isArray(tabs) && tabs.length === 1 && tabs[0].page && !tabs[0].active) await page.selectTab(tabs[0].page);
    } catch {}
}

export const drawCommand = cli({
    site: 'aistudio-draw',
    name: 'draw',
    access: 'write',
    description: 'Generate or edit (with reference images) an image with Nano Banana 3 (or another image model) in Google AI Studio and save the full-resolution result',
    domain: 'aistudio.google.com',
    strategy: Strategy.COOKIE,
    browser: true,
    siteSession: 'persistent',
    navigateBefore: false,
    defaultFormat: 'json',
    args: [
        { name: 'prompt', positional: true, required: true, help: 'Image prompt' },
        { name: 'out', required: true, help: 'Output file path (absolute)' },
        { name: 'rt', default: 'Auto', help: `Aspect ratio: ${RATIOS.join(', ')}` },
        { name: 'res', default: '2K', help: 'Resolution: 1K, 2K, 4K (Nano Banana 3 also: Auto, 8K)' },
        { name: 'thinking', default: '', help: 'Thinking level (Nano Banana 3 only): Minimal, Medium, High; empty keeps the page default' },
        { name: 'model', default: DEFAULT_MODEL, help: 'AI Studio model id: gemini-nano-banana-3 (default) or gemini-3-pro-image' },
        { name: 'ref', default: '', help: 'Comma-separated absolute paths of reference images' },
        { name: 'timeout', type: 'int', required: false, default: 300, help: 'Max seconds to wait for the image' },
    ],
    columns: ['status', 'file', 'width', 'height', 'link'],
    func: async (page, kwargs) => {
        const out = path.resolve(String(kwargs.out));
        const ratio = String(kwargs.rt || 'Auto').trim();
        const res = String(kwargs.res || '2K').trim().toUpperCase();
        if (!RATIOS.includes(ratio)) throw new ArgumentError(`--rt must be one of ${RATIOS.join(', ')}`);
        if (!(res in RESOLUTIONS)) throw new ArgumentError('--res must be Auto, 1K, 2K, 4K or 8K');
        const thinking = String(kwargs.thinking || '').trim();
        const thinkingLabel = THINKING.find((t) => t.toLowerCase() === thinking.toLowerCase()) || '';
        if (thinking && !thinkingLabel) throw new ArgumentError(`--thinking must be one of ${THINKING.join(', ')}`);
        const refs = String(kwargs.ref || '').split(',').map((s) => s.trim()).filter(Boolean).map((p) => path.resolve(p));
        for (const f of refs) {
            if (!fs.existsSync(f)) throw new ArgumentError(`Reference image not found: ${f}`);
        }
        let prompt = String(kwargs.prompt);
        if (refs.length) prompt = `以附带的参考图为基础编辑生成新图片。${prompt}`;

        await activateOwnTab(page);
        const MODEL = String(kwargs.model || DEFAULT_MODEL).trim();
        if (!/^[a-z0-9.-]+$/.test(MODEL)) throw new ArgumentError('--model must look like gemini-nano-banana-3');
        await page.goto(`https://aistudio.google.com/prompts/new_chat?model=${MODEL}`, { waitUntil: 'load', settleMs: 3000 });
        await activateOwnTab(page);
        await waitFor(page, `(() => !!document.querySelector('${PROMPT_BOX}') && !!document.querySelector('mat-select[aria-label="Resolution"]'))()`, 30, 'prompt box');
        const model = truthy(await page.evaluate(`(() => document.body.innerText.includes('${MODEL}'))()`));
        if (!model) throw new CommandExecutionError(`AI Studio did not select ${MODEL}`);

        // 默认开着的 Google 搜索对插画没用，关掉省时间、少一个出错环节
        const GROUNDING_OFF = 'button[aria-label="Remove Grounding with Google Search"]';
        if (truthy(await page.evaluate(`(() => !!document.querySelector('${GROUNDING_OFF}'))()`))) {
            await page.click(GROUNDING_OFF);
            await page.wait(1);
        }

        await chooseOption(page, 'Aspect ratio', ratio);
        await chooseOption(page, 'Resolution', res === 'AUTO' ? 'Auto' : res);
        if (thinkingLabel) {
            if (!truthy(await page.evaluate(`(() => !!document.querySelector('mat-select[aria-label="Thinking Level"]'))()`))) throw new ArgumentError(`--thinking is not supported by ${MODEL}`);
            await chooseOption(page, 'Thinking Level', thinkingLabel);
        }

        if (refs.length) {
            const COUNT_JS = `(() => document.querySelectorAll('img, ms-image-chunk, ms-file-chunk').length)()`;
            const before = Number(unwrap(await page.evaluate(COUNT_JS)));
            await page.setFileInput(refs, 'input[type=file]');
            // 参考图在输入区只是小缩略图；有新元素出现就算上传成功，最多等 8 秒后照常继续
            for (let i = 0; i < 8; i += 1) {
                await page.wait(1);
                if (Number(unwrap(await page.evaluate(COUNT_JS))) > before) break;
            }
            await page.wait(2);
        }

        await setPrompt(page, prompt);
        const seen = new Set((await evalJson(page, IMAGES_JS)).map((i) => i.src));
        // 参考图还在处理时 Run 会暂时不可用，点了没反应；发出后输入框会被清空，以此确认真正开始
        let started = false;
        for (let attempt = 0; attempt < 3 && !started; attempt += 1) {
            await waitFor(page, `(() => { const b = document.querySelector('${RUN_BUTTON}'); return !!b && !b.disabled && b.getAttribute('aria-disabled') !== 'true'; })()`, 30, 'enabled Run button');
            await page.click(RUN_BUTTON);
            for (let i = 0; i < 10 && !started; i += 1) {
                await page.wait(1);
                started = truthy(await page.evaluate(`(() => (document.querySelector('${PROMPT_BOX}')?.value || '').trim() === '')()`));
            }
        }
        if (!started) throw new CommandExecutionError('AI Studio: Run did not start the prompt');

        // 生成时先出 1K 预览，再出选定分辨率的原图；等到够大的新图出现并稳定
        const minWidth = RESOLUTIONS[res];
        const deadline = Date.now() + kwargs.timeout * 1000;
        let best = null;
        let stable = 0;
        let denied = '';
        while (Date.now() < deadline) {
            await page.wait(3);
            denied = String(unwrap(await page.evaluate(`(() => (document.body.innerText.match(/[^\\n]{0,40}(权限遭拒|Permission denied)[^\\n]{0,60}/i) || [''])[0])()`)) || '');
            if (denied) break;
            const fresh = (await evalJson(page, IMAGES_JS)).filter((i) => !seen.has(i.src));
            if (!fresh.length) continue;
            const top = fresh.reduce((a, b) => (Math.max(b.w, b.h) > Math.max(a.w, a.h) ? b : a));
            stable = best && best.src === top.src ? stable + 1 : 1;
            best = top;
            if (minWidth > 0 && Math.max(top.w, top.h) >= minWidth && stable >= 2) break;
            if (minWidth === 0 && stable >= 5) break; // Auto 不知道最终尺寸，等预览被原图替换后稳定一段时间再收
            if (stable >= 8) break; // 比例导致尺寸达不到阈值时，稳定足够久也收
        }
        const link = String(unwrap(await page.evaluate('location.href')) || '');
        if (denied && !best) throw new CommandExecutionError(`AI Studio refused: ${denied}`, `AI Studio sometimes rejects a run intermittently; retry once after a short wait, or use gemini-draw. ${link}`);
        if (!best) {
            if (Date.now() >= deadline) throw new TimeoutError('aistudio-draw draw', kwargs.timeout, `No image yet. Open ${link} to check.`);
            throw new EmptyResultError('aistudio-draw draw', `No generated image detected. Open ${link} to check.`);
        }

        const dataUrl = unwrap(await page.evaluate(`(async () => {
            const r = await fetch(${JSON.stringify(best.src)});
            const b = await r.blob();
            return await new Promise((ok, bad) => { const f = new FileReader(); f.onloadend = () => ok(String(f.result)); f.onerror = bad; f.readAsDataURL(b); });
        })()`));
        if (typeof dataUrl !== 'string' || !/^data:image\//.test(dataUrl)) {
            throw new CommandExecutionError('Failed to export the generated image', link);
        }
        fs.mkdirSync(path.dirname(out), { recursive: true });
        await saveBase64ToFile(dataUrl.replace(/^data:[^;]+;base64,/, ''), out);
        const full = Math.max(best.w, best.h) >= minWidth;
        const status = full ? 'saved' : `saved-preview (${res} not delivered${denied ? ': ' + denied : ''})`;
        return [{ status, file: out, width: best.w, height: best.h, link }];
    },
});
