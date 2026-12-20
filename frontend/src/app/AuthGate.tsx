import { Spin } from "antd";
import { useEffect, type ReactNode } from "react";
import { Navigate, useLocation, useNavigate } from "react-router-dom";

import { setOnUnauthorized } from "@/api/client";
import { useMe } from "@/api/hooks";
import { startLive, stopLive } from "@/lib/live";

export function AuthGate({ children }: { children: ReactNode }) {
  const me = useMe();
  const loc = useLocation();
  const nav = useNavigate();

  useEffect(() => {
    setOnUnauthorized(() => nav("/login", { replace: true, state: { from: loc.pathname } }));
  }, [nav, loc.pathname]);

  useEffect(() => {
    if (!me.data) return;
    startLive();
    return () => stopLive();
  }, [me.data]);

  if (me.isLoading) {
    return (
      <div className="h-screen flex items-center justify-center">
        <Spin />
      </div>
    );
  }
  if (!me.data) return <Navigate to="/login" replace state={{ from: loc.pathname }} />;
  return <>{children}</>;
}
