# Procedure 4: Set up MCP servers for AI agents

The Model Context Protocol (MCP) lets an AI agent use outside tools.

| Server | What it does | Sign-in needed? |
|---|---|---|
| **Microsoft Learn MCP Server** | Searches and reads official Microsoft docs and code samples. It helps agents write correct Azure code. | No |
| **Azure MCP Server** | Lets an agent list, create, and manage Azure resources. | Yes. It uses your Azure sign-in. |

**Caution:** The Azure MCP Server acts with your permissions. Your team account inherits Owner on `hack-rg`, so an agent using that sign-in can change or delete resources and grant access within the group. Check each action before you approve it, especially role assignments. Use a separate Reader-only identity for read-only work; adding Reader to your Owner account does not reduce its permissions.

## Set up the Microsoft Learn MCP Server

The server address is `https://learn.microsoft.com/api/mcp`.

### In Visual Studio Code with GitHub Copilot

**You need:** Visual Studio Code (https://code.visualstudio.com/download) and GitHub Copilot (https://code.visualstudio.com/docs/copilot/setup).

1. In your project folder, create a folder named `.vscode`.
2. In `.vscode`, create a file named `mcp.json`.
3. Put this text in the file:

```json
{
  "servers": {
    "microsoft-learn": {
      "type": "http",
      "url": "https://learn.microsoft.com/api/mcp"
    }
  }
}
```

4. Save the file.
5. Open GitHub Copilot Chat. Select **Agent** mode.
6. Select the tools icon. Make sure `microsoft-learn` is on the list.
7. Test it. Ask: `How do I create an Azure Container Registry with the Azure CLI?`
8. If Copilot asks for permission to use the tool, select **Continue**.

### In GitHub Copilot CLI

1. Start the CLI. Run `copilot`.
2. Run `/plugin install microsoftdocs/mcp`.
3. Restart the CLI.

### In Claude Code

Install [Claude Code](https://code.claude.com/docs/en/overview), then choose one setup method.

**Plugin:** Start Claude Code with `claude`, run these commands inside it, then restart:

```text
/plugin marketplace add microsoftdocs/mcp
/plugin install microsoft-docs@microsoft-docs-marketplace
```

**Direct MCP alternative:** Instead of installing the plugin, run this command in your terminal:

```shell
claude mcp add --transport http microsoft-learn https://learn.microsoft.com/api/mcp
```

Start or restart Claude Code. Run `/mcp` to check the connection, then ask the documentation test question above. Approve tool use when prompted. Do not configure both methods for the same server.

### In other tools

Use the same server address. Select the **HTTP** or **streamable HTTP** server type. For other tools, see https://aka.ms/learnmcpdocs/repo.

### Optional: Tell the agent when to use it

Add this text to your agent instructions, for example `.github/copilot-instructions.md`:

```
Use the tools microsoft_docs_search, microsoft_docs_fetch, and microsoft_code_sample_search
to check Azure and Microsoft documentation before you write Azure code.
```

The tools it gives to the agent are `microsoft_docs_search`, `microsoft_docs_fetch`, and `microsoft_code_sample_search`.

More information: https://learn.microsoft.com/training/support/mcp-get-started

---

## Set up the Azure MCP Server

### Step 1: Install the tools

**Dev container scope:** The `.devcontainer\devcontainer.json` setup described in **Procedure 2: Prepare the CLI environment** includes Azure CLI, Bicep, and PowerShell, but not Node.js/npm or an MCP client. Use an IT-approved environment for npm-based MCP setup. If your organization blocks package installation, request an approved setup from IT; do not bypass the restriction.

1. Install Node.js (https://nodejs.org). It runs the server with `npx`.
2. Install the Azure CLI (https://learn.microsoft.com/cli/azure/install-azure-cli).

### Step 2: Sign in to Azure

**Before signing in:** The original trial owner must complete Procedure 2 using either `scripts\bootstrap-team.sh` or `scripts\bootstrap-team.ps1`, or the manual alternative, and distribute the member-account credentials. Do not run these bootstrap scripts as a participant or through the MCP server. If this environment is still signed in as the trial owner after setup, run `az logout` before signing in with your assigned member account.

1. Open a terminal.
2. Run `az login --tenant "<tenant-id>"`, using the tenant ID from Procedure 1.
3. Sign in with your assigned `onmicrosoft.com` member account from Procedure 2, not the personal Microsoft account used to create the trial. Complete any password-change and MFA prompts.
4. Run `az account set --subscription "<subscription-id>"`, using the trial subscription ID from Procedure 1.
5. Run `az account show`. Confirm that `tenantId`, the subscription `id`, and `user.name` match your assigned account and team subscription.

Keep your Azure CLI sign-in local. Do not put user passwords in MCP configuration files or command arguments.

### Step 3: Make sure you have the correct roles

Your member account inherits **Owner** on `hack-rg` through **Azure Admin** from Procedure 2. This lets you manage resources and assign roles to managed identities within `hack-rg`, but does not itself grant sandbox or service data access. The group also needs **Container Apps SandboxGroup Data Owner** for Sandboxes and the relevant service roles from **Procedure 3**, such as **Storage Blob Data Contributor** for Blob data. Any group member can assign missing human-access roles to **Azure Admin**, not individual users, and least-privilege application roles directly to managed identities on resources within `hack-rg`.

### Step 4A: Connect it in Visual Studio Code

**Option 1 (easy):** Install the extension *Azure MCP Server* from https://marketplace.visualstudio.com/items?itemName=ms-azuretools.vscode-azure-mcp-server. Then open GitHub Copilot Chat in **Agent** mode and refresh the tools list.

**Option 2 (by project):**

1. Open the file `.vscode\mcp.json`. Create it if it does not exist.
2. Add this text. If the file has a `microsoft-learn` entry, add the new entry next to it.

```json
{
  "servers": {
    "microsoft-learn": {
      "type": "http",
      "url": "https://learn.microsoft.com/api/mcp"
    },
    "Azure MCP Server": {
      "command": "npx",
      "args": ["-y", "@azure/mcp@latest", "server", "start"]
    }
  }
}
```

3. Save the file.
4. Open GitHub Copilot Chat. Select **Agent** mode.
5. Select the tools icon. Search for `Azure MCP Server`. Make sure that it appears.

### Step 4B: Connect it in GitHub Copilot CLI

1. Run `copilot`.
2. Run `/mcp add`.
3. Fill in the form:

| Field | Value |
|---|---|
| Server Name | `azure-mcp` |
| Server Type | `1` (Local) |
| Command | `npx -y @azure/mcp@latest server start` |
| Environment Variables | Leave blank |
| Tools | `*` |

4. Press **Ctrl+S**. Press **Esc**.
5. Run `/mcp show`. Make sure that `azure-mcp` appears.

### Step 4C: Connect it in Claude Code

Choose one method after completing the Azure sign-in above.

**Plugin:** Start Claude Code with `claude` and run:

```text
/plugin install azure@claude-plugins-official
```

Restart Claude Code after installation. If the official marketplace is not configured, run `/plugin marketplace add anthropics/claude-plugins-official`, then retry the install.

**Direct MCP alternative:** Instead of the plugin, run this command in your terminal:

```shell
claude mcp add azure-mcp -- npx -y @azure/mcp@latest server start
```

On native Windows, if Claude Code cannot launch `npx` directly, use:

```shell
claude mcp add azure-mcp -- cmd /c npx -y @azure/mcp@latest server start
```

Use only one method. Start or restart Claude Code, run `/mcp`, and confirm the Azure server is connected. It uses your local Azure sign-in; do not enter a password in the server configuration.

### Step 5: Test it

1. Ask the agent: `List my Azure resource groups.`
2. If the agent asks for permission, select **Continue**.
3. Make sure that `hack-rg` appears in the answer.
4. Try another prompt: `List the storage accounts in hack-rg.`

### If you have a problem

- If the agent says it is not signed in, repeat Step 2 with the team tenant and your assigned member account. Restart the editor or CLI client.
- If the agent gets a `403` error, check the operation's required role in **Procedure 3**. Confirm your **Azure Admin** membership, its Owner assignment on `hack-rg`, and any required service data-access role. For managed-identity access, check the identity's own role on the target resource. Subscription-level operations or targets outside `hack-rg` require help from the relevant admin. Allow time for role or membership changes to propagate, then sign in again.
- If the server does not start, make sure that `node --version` works.
- If the agent cannot see your resources, run `az account show`. Check the tenant, subscription, and member sign-in name. Confirm that the original trial owner completed the setup script in **Procedure 2** (or manual Part D) and that you completed its Part E access checks. For an interrupted script run, the trial owner should follow Procedure 2's rerun guidance; participants should not run bootstrap scripts themselves.

### For agents that run in a sandbox

An agent in a sandbox has no `az login`. Do not copy your own credentials into a sandbox. Instead:
- Use a **managed identity** with the smallest roles it needs. Sandbox groups support a managed identity. See https://learn.microsoft.com/azure/container-apps/sandboxes-quickstart-bicep.
- Store secrets as sandbox secrets.
- Use an egress policy to limit outbound access. See https://learn.microsoft.com/azure/container-apps/sandboxes-egress-policies.

More information:
- Azure MCP Server overview: https://learn.microsoft.com/azure/developer/azure-mcp-server/get-started
- VS Code setup: https://learn.microsoft.com/azure/developer/azure-mcp-server/get-started/tools/visual-studio-code
- GitHub Copilot CLI setup: https://learn.microsoft.com/azure/developer/azure-mcp-server/how-to/github-copilot-cli
- Microsoft Learn plugin setup for Claude Code: https://learn.microsoft.com/training/support/mcp-get-started
- Claude Code MCP configuration: https://code.claude.com/docs/en/mcp
- Source code and docs: https://github.com/microsoft/mcp/tree/main/servers/Azure.Mcp.Server
