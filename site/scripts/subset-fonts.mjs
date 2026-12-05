// 生成自托管字体：扫描 index.html 与 src/** 的实际字符，把中文字体子集化为 woff2。
// 拉丁等宽字体直接取 @fontsource 的 latin 子集文件。
// 用法：node scripts/subset-fonts.mjs（pnpm build 会自动先执行）
import { access, copyFile, mkdir, readFile, readdir, writeFile } from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import subsetFont from 'subset-font'

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const outDir = path.join(root, 'public', 'fonts')

const EXTRA =
  ' !"#$%&\'()*+,-./0123456789:;<=>?@ABCDEFGHIJKLMNOPQRSTUVWXYZ[\\]^_`abcdefghijklmnopqrstuvwxyz{|}~' +
  '，。、；：？！“”‘’（）《》〈〉「」『』【】—…·～￥％' +
  'αβγΔλμπσφ→←↑↓↗×÷≤≥±≈∞°′″⌘⌥⇧⏎✓✗'

async function exists(p) {
  try {
    await access(p)
    return true
  } catch {
    return false
  }
}

async function walk(dir) {
  if (!(await exists(dir))) return []
  const out = []
  for (const entry of await readdir(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name)
    if (entry.isDirectory()) out.push(...(await walk(full)))
    else out.push(full)
  }
  return out
}

async function collectText() {
  const files = [path.join(root, 'index.html'), ...(await walk(path.join(root, 'src')))]
  let text = EXTRA
  for (const file of files) {
    if (/\.(ts|html|css)$/.test(file)) text += await readFile(file, 'utf8')
  }
  return [...new Set([...text])].filter((c) => c.codePointAt(0) >= 0x20).join('')
}

async function subset(srcRel, outName, text) {
  const src = path.join(root, 'node_modules', srcRel)
  if (!(await exists(src))) {
    console.warn(`[fonts] 缺少 ${srcRel}，保留已有的 ${outName}`)
    return
  }
  const out = await subsetFont(await readFile(src), text, { targetFormat: 'woff2' })
  await writeFile(path.join(outDir, outName), out)
  console.log(`[fonts] ${outName} ${(out.length / 1024).toFixed(1)} KB（${text.length} 个字符）`)
}

async function copy(srcRel, outName) {
  const src = path.join(root, 'node_modules', srcRel)
  if (!(await exists(src))) {
    console.warn(`[fonts] 缺少 ${srcRel}，保留已有的 ${outName}`)
    return
  }
  await copyFile(src, path.join(outDir, outName))
  console.log(`[fonts] ${outName}（直接复制）`)
}

await mkdir(outDir, { recursive: true })
const text = await collectText()
await subset('@expo-google-fonts/noto-serif-sc/400Regular/NotoSerifSC_400Regular.ttf', 'noto-serif-sc-400.woff2', text)
await subset('@expo-google-fonts/noto-serif-sc/600SemiBold/NotoSerifSC_600SemiBold.ttf', 'noto-serif-sc-600.woff2', text)
await copy('@fontsource/jetbrains-mono/files/jetbrains-mono-latin-400-normal.woff2', 'jetbrains-mono-400.woff2')
await copy('@fontsource/jetbrains-mono/files/jetbrains-mono-latin-500-normal.woff2', 'jetbrains-mono-500.woff2')
