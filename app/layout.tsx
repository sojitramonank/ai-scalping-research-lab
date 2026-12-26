import './globals.css';
import type { Metadata } from 'next';
export const metadata: Metadata = { title: 'AI Scalping Research Lab', description: 'Private paper-only quantitative research' };
export default function RootLayout({children}:{children:React.ReactNode}){return <html lang="en"><body>{children}</body></html>}
