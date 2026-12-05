export interface Sticker {
  id: string
  label: string
  src: string
}

/** 月白的头像与表情包（素材：半身像与表情包 v3 无标题版）。 */
export const AVATAR = '/assets/yuebai/avatar.webp'

export const STICKERS: Record<string, Sticker> = {
  happy: { id: 'happy', label: '开心', src: '/assets/yuebai/stickers/happy.webp' },
  smug: { id: 'smug', label: '得意', src: '/assets/yuebai/stickers/smug.webp' },
  surprised: { id: 'surprised', label: '惊讶', src: '/assets/yuebai/stickers/surprised.webp' },
  sleepy: { id: 'sleepy', label: '困', src: '/assets/yuebai/stickers/sleepy.webp' },
  speechless: { id: 'speechless', label: '无语', src: '/assets/yuebai/stickers/speechless.webp' },
  angry: { id: 'angry', label: '生气', src: '/assets/yuebai/stickers/angry.webp' },
  love: { id: 'love', label: '喜欢', src: '/assets/yuebai/stickers/love.webp' },
  confused: { id: 'confused', label: '疑惑', src: '/assets/yuebai/stickers/confused.webp' },
  eat: { id: 'eat', label: '吃', src: '/assets/yuebai/stickers/eat.webp' },
  sad: { id: 'sad', label: '难过', src: '/assets/yuebai/stickers/sad.webp' },
}

/** 群友发表情包时随机从这里挑一张。 */
export const HUMAN_STICKERS: readonly string[] = ['happy', 'love', 'eat', 'surprised', 'sleepy']
