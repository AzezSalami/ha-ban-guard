import { LitElement, css, html, nothing } from "lit";
import { customElement, property, state } from "lit/decorators.js";
import type { Ctx } from "../context";
import { describeClient } from "../logic/client";
import { flag, formatDateTime, formatDuration } from "../logic/format";
import { shared } from "../styles";
import type { SessionRecord } from "../types";

const PAGE = 100;

/** Past sessions: who connected, from where, with what, for how long, and how it ended. */
@customElement("bg-session-history")
export class BgSessionHistory extends LitElement {
  @property({ attribute: false }) ctx!: Ctx;
  @property({ type: Number }) revision = 0;
  @state() private records: SessionRecord[] | null = null;
  @state() private enabled = true;
  @state() private retentionDays = 30;
  @state() private more = false;
  @state() private search = "";

  protected override updated(changed: Map<string, unknown>): void {
    if (changed.has("revision") || changed.has("ctx")) void this.load();
  }

  private async load(): Promise<void> {
    try {
      const result = await this.ctx.api.sessionHistory({ limit: PAGE });
      this.records = result.sessions;
      this.enabled = result.enabled;
      this.retentionDays = result.retention_days;
      this.more = result.sessions.length === PAGE;
    } catch (err) {
      this.ctx.error(err);
    }
  }

  private async loadMore(): Promise<void> {
    const last = this.records?.[this.records.length - 1];
    if (!last) return;
    try {
      const result = await this.ctx.api.sessionHistory({ limit: PAGE, before: last.id });
      this.records = [...(this.records ?? []), ...result.sessions];
      this.more = result.sessions.length === PAGE;
    } catch (err) {
      this.ctx.error(err);
    }
  }

  private isMatch(r: SessionRecord): boolean {
    const needle = this.search.trim().toLowerCase();
    if (!needle) return true;
    const client = describeClient(r.client_id, r.client_name, r.user_agent).label;
    return [r.user ?? "", r.ip, client, r.country ?? ""]
      .join(" ")
      .toLowerCase()
      .includes(needle);
  }

  private ending(r: SessionRecord) {
    const { t } = this.ctx;
    const reason = r.end_reason ?? "closed";
    const cls = reason === "banned" ? "bad" : reason === "disconnected" ? "warn" : "";
    const by = r.ended_by ? ` · ${t("sessions.history.by", { user: r.ended_by })}` : "";
    return html`<span class="chip ${cls}">${t(`sessions.history.end.${reason}`)}</span>${by}`;
  }

  protected override render() {
    const { t, language } = this.ctx;
    if (this.records === null) return nothing;
    const rows = this.records.filter((r) => this.isMatch(r));
    return html`<ha-card>
      <div class="row toolbar">
        <h2>${t("sessions.history.title")}</h2>
        <span class="spacer"></span>
        ${this.records.length
          ? html`<input
              type="search"
              class="search"
              placeholder=${t("common.search")}
              aria-label=${t("sessions.history.search")}
              .value=${this.search}
              @input=${(e: Event) => (this.search = (e.target as HTMLInputElement).value)}
            />`
          : nothing}
      </div>
      ${!this.enabled
        ? html`<p class="banner">${t("sessions.history.off")}</p>`
        : nothing}
      ${!this.records.length
        ? html`<p class="muted">${t("sessions.history.empty")}</p>`
        : !rows.length
          ? html`<p class="muted">${t("sessions.history.no_match")}</p>`
          : html`<div class="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>${t("sessions.col_user")}</th>
                    <th>${t("sessions.col_ip")}</th>
                    <th>${t("sessions.col_client")}</th>
                    <th>${t("sessions.history.col_connected")}</th>
                    <th>${t("sessions.history.col_duration")}</th>
                    <th>${t("sessions.history.col_ended")}</th>
                  </tr>
                </thead>
                <tbody>
                  ${rows.map((r) => {
                    const client = describeClient(r.client_id, r.client_name, r.user_agent);
                    return html`<tr>
                      <td class="user">${r.user ?? t("sessions.unknown_user")}</td>
                      <td class="ip">
                        <button
                          class="link mono"
                          @click=${() => this.ctx.openDetails(r.ip)}
                          aria-label=${t("common.details", { ip: r.ip })}
                        >
                          ${r.country ? `${flag(r.country)} ` : ""}${r.ip}
                        </button>
                      </td>
                      <td class="client" title=${r.user_agent ?? ""}>
                        ${client.label || t("common.unknown")}
                      </td>
                      <td class="time">${formatDateTime(r.connected_at, language)}</td>
                      <td class="duration">
                        ${r.ended_at ? formatDuration(r.connected_at, r.ended_at) : ""}
                      </td>
                      <td class="ended" title=${formatDateTime(r.ended_at, language)}>
                        ${this.ending(r)}
                      </td>
                    </tr>`;
                  })}
                </tbody>
              </table>
            </div>`}
      ${this.more
        ? html`<div class="row more">
            <button @click=${this.loadMore}>${t("activity.load_more")}</button>
          </div>`
        : nothing}
      <p class="help">${t("sessions.history.privacy", { days: this.retentionDays })}</p>
    </ha-card>`;
  }

  static override styles = [
    shared,
    css`
      :host {
        display: block;
        margin-top: 12px;
      }
      h2 {
        margin: 0;
      }
      .toolbar {
        margin-bottom: 8px;
      }
      .search {
        width: auto;
        flex: 0 1 260px;
      }
      .link {
        border: none;
        padding: 0;
        min-height: 0;
        border-radius: 0;
        text-align: start;
      }
      .time,
      .duration,
      .ended {
        white-space: nowrap;
        font-size: 0.85rem;
      }
      .more {
        justify-content: center;
        margin-top: 12px;
      }
      @media (max-width: 600px) {
        thead {
          display: none;
        }
        table,
        tbody {
          display: block;
        }
        tr {
          display: grid;
          grid-template-columns: 1fr auto;
          grid-template-areas: "user ended" "ip ip" "client client" "time duration";
          gap: 2px 8px;
          padding: 10px 4px;
          border-bottom: 1px solid var(--divider-color);
        }
        td {
          border: none;
          padding: 0;
        }
        td.user {
          grid-area: user;
          font-weight: 500;
        }
        td.ended {
          grid-area: ended;
        }
        td.ip {
          grid-area: ip;
        }
        td.ip .mono {
          word-break: normal;
        }
        td.client {
          grid-area: client;
          color: var(--secondary-text-color);
          font-size: 0.85rem;
        }
        td.time {
          grid-area: time;
          color: var(--secondary-text-color);
        }
        td.duration {
          grid-area: duration;
          justify-self: end;
          color: var(--secondary-text-color);
        }
        td.ended {
          justify-self: end;
        }
      }
    `,
  ];
}
