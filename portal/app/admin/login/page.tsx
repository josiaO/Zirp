import LoginForm from "@/components/admin/LoginForm";
import { secureCookies } from "@/lib/zirp";

export const dynamic = "force-dynamic";

export default async function LoginPage() {
  return <LoginForm secure={await secureCookies()} />;
}
