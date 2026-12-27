import type { Metadata } from "next";
import type { ReactNode } from "react";
import { Clock } from "@/components/ui/Clock";
import "./globals.css";

export const metadata: Metadata = {
  title: "TradeFastly — Indian F&O Strategy Builder, Simulator & Backtester",
  description:
    "Zero-lag Dark Mode Indian F&O Backtester, Simulator, Option Chain, Charts & Strategy Builder for NIFTY, BANKNIFTY, FINNIFTY, and SENSEX.",
};

// If the page's own code never starts (a lost download, an old browser), it would say "Connecting…" for ever.
const STUCK = `(function(){function offer(){if(window.tfStarted||document.getElementById("tf-stuck"))return;
var d=document.createElement("div");d.id="tf-stuck";d.setAttribute("role","alert");
d.style.cssText="position:fixed;left:0;right:0;bottom:0;z-index:99;padding:16px;background:#7f1d1d;color:#fff;font:14px sans-serif;text-align:center";
d.textContent="The app did not finish loading. ";var b=document.createElement("button");b.textContent="Reload";
b.style.cssText="margin-left:8px;padding:8px 16px;border-radius:8px;background:#fff;color:#111;font-weight:700";
b.onclick=function(){location.reload()};d.appendChild(b);document.body.appendChild(d)}
setTimeout(offer,25000);
window.addEventListener("error",function(e){if(e.target&&e.target.tagName==="SCRIPT")setTimeout(offer,1500)},true)})()`;

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en" className="dark" data-theme="dark">
      <head>
        <meta name="color-scheme" content="dark" />
      </head>
      <body className="min-h-screen bg-[#0b0f17] text-slate-100 antialiased selection:bg-blue-500/30">
        {children}
        <Clock />
        <script dangerouslySetInnerHTML={{ __html: STUCK }} />
      </body>
    </html>
  );
}
