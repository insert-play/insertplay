import { ButtonItem, ConfirmModal, PanelSectionRow, showModal } from "@decky/ui";
import { useEffect, useState } from "react";
import { VpnResult, VpnStatus, vpnInstall, vpnLogin, vpnRemove, vpnStart, vpnStatus } from "../backend";
import { failed } from "./common";

const small = { fontSize: "0.8em", opacity: 0.7 } as const;
/** Outside the component: the panel may remount while a removal runs. */
let removing = false;
const RELAYS: Record<string, string> = { sao: "São Paulo", mia: "Miami", nyc: "Nova York", dfw: "Dallas" };

function serverLine(status: VpnStatus): string | null {
  const s = status.server;
  if (!s) return null;
  const ms = s.ms != null ? ` · ${Math.round(s.ms)} ms` : "";
  switch (s.state) {
    case "direct":
      return `Servidor: conexão direta${ms}`;
    case "relay":
      return `Servidor: pelo relay ${RELAYS[s.relay] ?? s.relay}${ms} (mais lento)`;
    case "idle":
      return "Servidor: online, sem tráfego recente";
    case "offline":
      return "Servidor: fora do ar na VPN";
    case "missing":
      return `Servidor: ${s.host} não está nesta VPN`;
  }
}

/** "Acesso de fora de casa" (#111): installs, logs in and removes the plugin's own Tailscale.
 *  The server URL itself is changed in the fields above. */
export function VpnSection({ serverUrl }: { serverUrl: string | null }) {
  const [status, setStatus] = useState<VpnStatus | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [message, setMessage] = useState<{ text: string; error: boolean } | null>(null);

  const read = (probe = false) =>
    vpnStatus(probe)
      .then((s) => s && setStatus(s))
      .catch(() => undefined);

  useEffect(() => {
    void read(true);
  }, [serverUrl]);
  const waiting = status?.state === "needs_login" || status?.state === "starting" || Boolean(status?.login.running);
  useEffect(() => {
    // fast while the user authorizes the device on the phone; slow otherwise
    const timer = setInterval(() => void read(), waiting ? 2000 : 15000);
    return () => clearInterval(timer);
  }, [waiting]);

  const act = async (name: string, call: () => Promise<VpnResult | null>) => {
    setBusy(name);
    setMessage(null);
    try {
      const result = await call();
      if (!result) throw new Error("veja o log de eventos");
      if (!result.ok) setMessage({ text: result.message, error: true });
      else setStatus(result.status);
    } catch (err) {
      failed("Tailscale", err);
    } finally {
      setBusy(null);
    }
  };
  const remove = () =>
    showModal(
      <ConfirmModal
        strTitle="Remover o Tailscale"
        strDescription={`Desconecta este aparelho da VPN e apaga o Tailscale do InsertPlay (programa, serviço e configuração). Fora de casa, o servidor deixa de responder: volte o endereço do servidor para o da rede de casa. Depois, apague a máquina "${status?.hostname ?? ""}" no painel do Tailscale (login.tailscale.com/admin/machines).`}
        strOKButtonText="Remover"
        strCancelButtonText="Voltar"
        onOK={async () => {
          // the modal closes at once and removing takes a few seconds (logout): one run only,
          // and the section says it is removing (a second press used to run it again)
          if (removing) return;
          removing = true;
          const name = status?.hostname ?? "";
          setBusy("remove");
          setMessage(null);
          try {
            const result = await vpnRemove();
            if (!result) throw new Error("veja o log de eventos");
            setMessage(
              result.ok
                ? { text: `Tailscale removido. Apague a máquina "${name}" no painel do Tailscale.`, error: false }
                : { text: `Ficou para trás: ${result.left.join(", ")}`, error: true },
            );
          } catch (err) {
            failed("Tailscale", err);
          } finally {
            removing = false;
            setBusy(null);
            void read();
          }
        }}
      />,
    );

  if (!status) return null;
  const onVpnUrl = Boolean(status.server) || /^https?:\/\/100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\./.test(serverUrl ?? "");
  const s = status.state;
  const line = serverLine(status);
  return (
    <>
      <PanelSectionRow>
        <div style={{ fontWeight: "bold" }}>Acesso de fora de casa</div>
        <div style={small}>
          {s === "not_installed" &&
            `Instala o Tailscale ${status.version} só para o InsertPlay (sem root, ~40 MB), para alcançar o servidor de qualquer lugar sem abrir portas em casa.`}
          {s === "stopped" && "Tailscale instalado, mas parado."}
          {s === "starting" && "Tailscale iniciando…"}
          {(s === "needs_login" || s === "needs_auth") &&
            (status.login.authUrl
              ? "Abra o link abaixo (ou leia o QR code com o celular) e autorize este aparelho na sua conta do Tailscale."
              : "Tailscale instalado. Entre na sua conta do Tailscale para conectar este aparelho.")}
          {s === "running" && `Conectado à VPN como ${status.hostname}${status.ips[0] ? ` (${status.ips[0]})` : ""}.`}
        </div>
        {s === "running" && line && (
          <div style={{ ...small, color: status.server?.state === "direct" || status.server?.state === "relay" ? undefined : "#e57373" }}>
            {line}
          </div>
        )}
        {s === "running" && !onVpnUrl && (
          <div style={small}>
            O servidor ainda usa o endereço da rede de casa. Para usar fora de casa, troque o endereço do servidor para o
            da VPN (ex.: http://100.x.y.z:8080/) em "Alterar servidor".
          </div>
        )}
        {status.login.error && s !== "running" && (
          <div style={{ fontSize: "0.8em", color: "#e57373", wordBreak: "break-all" }}>Login: {status.login.error}</div>
        )}
      </PanelSectionRow>
      {(s === "needs_login" || s === "needs_auth") && status.login.authUrl && (
        <PanelSectionRow>
          <div style={{ fontSize: "0.85em", wordBreak: "break-all" }}>{status.login.authUrl}</div>
          {status.login.qr && (
            <div style={{ display: "flex", justifyContent: "center", padding: "8px 0" }}>
              <img
                src={status.login.qr}
                alt="QR code do login do Tailscale"
                style={{ width: 192, height: 192, imageRendering: "pixelated", background: "white", padding: 8 }}
              />
            </div>
          )}
        </PanelSectionRow>
      )}
      {busy && busy !== "probe" && (
        <PanelSectionRow>
          <div style={small}>
            {{ install: "Baixando e instalando o Tailscale…", start: "Iniciando o Tailscale…", login: "Gerando o link de login…", remove: "Removendo o Tailscale…" }[busy] ?? "Aguarde…"}
          </div>
        </PanelSectionRow>
      )}
      {message && (
        <PanelSectionRow>
          <div style={{ fontSize: "0.8em", color: message.error ? "#e57373" : undefined, opacity: message.error ? 1 : 0.7 }}>
            {message.text}
          </div>
        </PanelSectionRow>
      )}
      {s === "not_installed" && (
        <PanelSectionRow>
          <ButtonItem layout="below" disabled={busy !== null} onClick={() => void act("install", vpnInstall)}>
            {busy === "install" ? "Instalando…" : "Instalar Tailscale"}
          </ButtonItem>
        </PanelSectionRow>
      )}
      {s === "stopped" && (
        <PanelSectionRow>
          <ButtonItem layout="below" disabled={busy !== null} onClick={() => void act("start", vpnStart)}>
            {busy === "start" ? "Iniciando…" : "Iniciar Tailscale"}
          </ButtonItem>
        </PanelSectionRow>
      )}
      {(s === "needs_login" || s === "needs_auth") && (
        <PanelSectionRow>
          <ButtonItem layout="below" disabled={busy !== null} onClick={() => void act("login", vpnLogin)}>
            {status.login.authUrl || status.login.error ? "Gerar novo link de login" : "Entrar no Tailscale"}
          </ButtonItem>
        </PanelSectionRow>
      )}
      {s === "running" && status.server && (
        <PanelSectionRow>
          <ButtonItem
            layout="below"
            disabled={busy !== null}
            onClick={() => {
              setBusy("probe");
              void read(true).finally(() => setBusy(null));
            }}
          >
            {busy === "probe" ? "Testando…" : "Testar conexão com o servidor"}
          </ButtonItem>
        </PanelSectionRow>
      )}
      {s !== "not_installed" && (
        <PanelSectionRow>
          <ButtonItem layout="below" disabled={busy !== null} onClick={remove}>
            {busy === "remove" ? "Removendo…" : "Remover Tailscale"}
          </ButtonItem>
        </PanelSectionRow>
      )}
    </>
  );
}
