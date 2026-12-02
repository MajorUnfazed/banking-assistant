import { useEffect, useRef } from "react";
import { BookOpen, X } from "lucide-react";
import type { CitationItem } from "../types";

export function citationKey(item: CitationItem, idx: number): string {
  return `${item.document_id}::${item.section}::${idx}`;
}

interface CitationsDrawerProps {
  open: boolean;
  citations: CitationItem[];
  selectedKey: string | null;
  selectionTick: number;
  onSelectCitation: (key: string) => void;
  onClose: () => void;
}

export function CitationsDrawer({
  open,
  citations,
  selectedKey,
  selectionTick,
  onSelectCitation,
  onClose,
}: CitationsDrawerProps) {
  const cardRefs = useRef<Record<string, HTMLElement | null>>({});

  useEffect(() => {
    if (!open || !selectedKey) return;
    const node = cardRefs.current[selectedKey];
    if (node) {
      node.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
  }, [open, selectedKey, selectionTick]);

  if (!open) return null;

  return (
    <aside className="citations-drawer" aria-label="Verifiable Citations Drawer">
      <div className="drawer-header">
        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
          <BookOpen size={16} color="var(--accent-primary)" />
          <span style={{ fontWeight: 600, fontSize: 13 }}>
            Verifiable Citations ({citations.length})
          </span>
        </div>
        <button className="btn-secondary" type="button" onClick={onClose} title="Close drawer">
          <X size={14} />
        </button>
      </div>

      <div className="drawer-body">
        {citations.length === 0 ? (
          <div style={{ fontSize: 12, color: "var(--text-muted)", padding: "12px 4px" }}>
            No policy or product document citations are attached to the selected response. Ask a
            banking policy or product question (e.g., wire transfer fees, loans, cards, or savings
            terms) to inspect grounded source snippets here.
          </div>
        ) : (
          citations.map((item, idx) => {
            const key = citationKey(item, idx);
            const isSelected = key === selectedKey;
            return (
              <article
                key={key}
                ref={(el) => {
                  cardRefs.current[key] = el;
                }}
                onClick={() => onSelectCitation(key)}
                className={`citation-card ${isSelected ? "highlighted" : ""}`}
              >
                <div className="citation-card-top">
                  <span className="citation-doc-id mono">
                    {item.document_id} · v{item.version}
                  </span>
                  <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                    {isSelected && <span className="selected-pill">Selected</span>}
                    <span className={`validity-badge ${item.validity_status}`}>
                      {item.validity_status}
                    </span>
                  </div>
                </div>
                <div style={{ fontWeight: 600, fontSize: 13, marginBottom: 4 }}>
                  {item.product_name} — {item.section}
                </div>
                <div className="citation-meta mono">
                  <span>Eff: {item.effective_date}</span>
                  <span>Cat: {item.product_category}</span>
                  {item.page !== null && <span>p.{item.page}</span>}
                  <span>Src: {item.source}</span>
                  <span>Score: {(item.score * 100).toFixed(0)}%</span>
                </div>
                <div className="citation-snippet">{item.snippet}</div>
              </article>
            );
          })
        )}
      </div>
    </aside>
  );
}
