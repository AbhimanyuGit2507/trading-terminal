"use client";

import "./globals.css";
import AppError from "./error";

export default function GlobalError(props: { error: Error; reset: () => void }) {
  return (
    <html lang="en" className="dark">
      <body className="min-h-screen bg-[#0b0f17]">
        <AppError {...props} />
      </body>
    </html>
  );
}
