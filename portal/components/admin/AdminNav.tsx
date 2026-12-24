"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

export type NavItem = { href: string; label: string; count?: number; also?: string };

/** Back office tabs; the page you are on is highlighted. */
export default function AdminNav({ items }: { items: NavItem[] }) {
  const path = usePathname();
  return (
    <nav className="flex min-w-0 flex-1 gap-0.5 overflow-x-auto text-[13px] [scrollbar-width:none] sm:gap-1 sm:text-sm">
      {items.map((item) => {
        const active = item.href === "/admin" ? path === "/admin" || (!!item.also && path.startsWith(item.also)) : path.startsWith(item.href);
        return (
          <Link key={item.href} href={item.href}
            className={`flex items-center gap-2 whitespace-nowrap rounded-full px-2.5 py-1.5 sm:px-3.5 font-semibold transition ${
              active ? "bg-white text-navy shadow-sm" : "text-white/75 hover:bg-white/10 hover:text-white"}`}>
            {item.label}
            {!!item.count && (
              <span className="grid h-5 min-w-5 place-items-center rounded-full bg-gold px-1.5 text-[11px] font-extrabold text-white">{item.count}</span>
            )}
          </Link>
        );
      })}
    </nav>
  );
}
