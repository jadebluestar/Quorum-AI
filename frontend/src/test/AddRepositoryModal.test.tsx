import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { AddRepositoryModal } from "../components/AddRepositoryModal";
import type { GithubRepoOption, RegisterRepositoryResponse } from "../types";

const { apiFetchMock, apiPostMock } = vi.hoisted(() => ({
  apiFetchMock: vi.fn(),
  apiPostMock: vi.fn(),
}));

vi.mock("../lib/api", async () => {
  const actual = await vi.importActual<typeof import("../lib/api")>("../lib/api");
  return { ...actual, apiFetch: apiFetchMock, apiPost: apiPostMock };
});

const REPOS: GithubRepoOption[] = [
  { github_repo_id: 1, owner: "acme", name: "widgets", full_name: "acme/widgets", private: false, already_registered: false },
  { github_repo_id: 2, owner: "acme", name: "gadgets", full_name: "acme/gadgets", private: true, already_registered: true },
];

function renderModal() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <AddRepositoryModal onClose={vi.fn()} />
    </QueryClientProvider>
  );
}

describe("AddRepositoryModal", () => {
  beforeEach(() => {
    apiFetchMock.mockReset();
    apiPostMock.mockReset();
    apiFetchMock.mockResolvedValue(REPOS);
  });

  it("lists repos and marks already-registered ones", async () => {
    renderModal();

    expect(await screen.findByText("acme/widgets")).toBeInTheDocument();
    expect(screen.getByText("acme/gadgets")).toBeInTheDocument();

    const buttons = screen.getAllByRole("button", { name: /^(Add|Added)$/ });
    expect(buttons.map((b) => b.textContent)).toEqual(["Add", "Added"]);
  });

  it("filters the list by search text", async () => {
    const user = userEvent.setup();
    renderModal();
    await screen.findByText("acme/widgets");

    await user.type(screen.getByPlaceholderText(/search your repositories/i), "gadgets");

    expect(screen.queryByText("acme/widgets")).not.toBeInTheDocument();
    expect(screen.getByText("acme/gadgets")).toBeInTheDocument();
  });

  it("adding a repo with a public backend_url shows webhook-created success", async () => {
    const user = userEvent.setup();
    const response: RegisterRepositoryResponse = {
      repository: { id: "repo-1", full_name: "acme/widgets", is_active: true },
      webhook_created: true,
      webhook_error: null,
      webhook_warning: null,
    };
    apiPostMock.mockResolvedValue(response);
    renderModal();
    await screen.findByText("acme/widgets");

    const addButtons = screen.getAllByRole("button", { name: "Add" });
    await user.click(addButtons[0]);

    await waitFor(() => expect(screen.getByText(/webhook created automatically/)).toBeInTheDocument());
    expect(apiPostMock).toHaveBeenCalledWith("/api/repositories", {
      github_repo_id: 1,
      owner: "acme",
      name: "widgets",
      full_name: "acme/widgets",
    });
  });

  it("adding a repo with a localhost backend_url shows the warning instead", async () => {
    const user = userEvent.setup();
    const response: RegisterRepositoryResponse = {
      repository: { id: "repo-1", full_name: "acme/widgets", is_active: true },
      webhook_created: false,
      webhook_error: null,
      webhook_warning: "BACKEND_URL is still http://localhost:8000 — GitHub can't deliver a webhook there.",
    };
    apiPostMock.mockResolvedValue(response);
    renderModal();
    await screen.findByText("acme/widgets");

    await user.click(screen.getAllByRole("button", { name: "Add" })[0]);

    await waitFor(() => expect(screen.getByText(/GitHub can't deliver a webhook there/)).toBeInTheDocument());
  });

  it("disables the button after a successful add", async () => {
    const user = userEvent.setup();
    apiPostMock.mockResolvedValue({
      repository: { id: "repo-1", full_name: "acme/widgets", is_active: true },
      webhook_created: true,
      webhook_error: null,
      webhook_warning: null,
    });
    renderModal();
    await screen.findByText("acme/widgets");

    const addButton = screen.getAllByRole("button", { name: "Add" })[0];
    await user.click(addButton);

    await waitFor(() => expect(screen.getAllByRole("button", { name: "Added" })).toHaveLength(2));
    expect(addButton).toBeDisabled();
  });
});
