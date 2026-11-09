"use client";

import { useState } from "react";
import { api } from "../lib/api";
import { STATUS_ORDER, statusLabel } from "../lib/format";
import type { ClaimStatus } from "../lib/types";
import { useFetch } from "../lib/useFetch";
import { ClaimTable } from "./ClaimTable";

type Filter = ClaimStatus | "all";

export function QueueView() {
  const { data: claims, error } = useFetch(api.listClaims);
  const [filter, setFilter] = useState<Filter>("all");

  if (error) {
    return <p role="alert">Could not load the claims: {error}</p>;
  }
  if (!claims) {
    return <p>Loading claims</p>;
  }

  const count = (status: ClaimStatus) =>
    claims.filter((claim) => claim.status === status).length;
  const shown =
    filter === "all"
      ? claims
      : claims.filter((claim) => claim.status === filter);

  return (
    <section>
      <div className="filters" role="group" aria-label="Filter by status">
        <button
          aria-pressed={filter === "all"}
          onClick={() => {
            setFilter("all");
          }}
          type="button"
        >
          All ({claims.length})
        </button>
        {STATUS_ORDER.map((status) => (
          <button
            key={status}
            aria-pressed={filter === status}
            onClick={() => {
              setFilter(status);
            }}
            type="button"
          >
            {statusLabel(status)} ({count(status)})
          </button>
        ))}
      </div>
      <div className="panel">
        <ClaimTable claims={shown} />
      </div>
    </section>
  );
}
