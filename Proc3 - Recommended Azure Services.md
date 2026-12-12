# Procedure 3: Recommended Azure services

We encourage you to use the following services to host your agent swarm. Create the services you need in **hack-rg**, already created by the team setup script in Procedure 2 (or its manual alternative). In the portal, type the **Portal search term** into the top search bar.

## Use the prepared CLI environment

Use a local Azure CLI installation or the optional Linux dev container from **Procedure 2: Prepare the CLI environment** for the CLI commands below. The container includes Azure CLI, Bicep, PowerShell, and Docker-in-Docker, but is not required. If you used the manual portal alternative, choose one of those CLI environments before running commands.

The original trial owner runs `scripts\bootstrap-team.sh` or `scripts\bootstrap-team.ps1` **for the team**, following Procedure 2, and can rerun the same command to complete missing setup without a reuse flag. Participants do not each rerun a bootstrap script. Continue here using your assigned member account for service setup; keep the original trial-owner account for subscription-level tasks.

The npm-based MCP setup in Procedure 4 is separate and requires an IT-approved environment where those tools and package downloads are permitted.

## Verify the existing resource group

1. Complete **Procedure 2: Run the team setup script (recommended)** and its **Part E** access checks first, or complete its manual alternative. The setup requests subscription provider registration, creates **hack-rg**, and assigns the **Azure Admin** group both **Owner** and **Container Apps SandboxGroup Data Owner** on that resource group.
2. In the portal, open **Resource groups** > **hack-rg**. Confirm its subscription and region, and use that region for the services below. If the group is missing or setup was interrupted, have the original trial owner follow Procedure 2's rerun guidance (or complete its manual Part D) before continuing. Do not rerun a bootstrap script as a participant.
3. Alternatively, with the [Azure CLI](https://learn.microsoft.com/cli/azure/install-azure-cli) installed, sign in with your assigned member account, select the subscription, and inspect the existing group:

```shell
az login --tenant "<tenant-id>"
az account set --subscription "<subscription-id>"
az group show --name hack-rg --query "{name:name, location:location, id:id}" --output table
```

Replace the placeholders with the IDs from Procedure 1. This command checks the group; it does not create it. Resource-group creation and the initial role assignments belong to the Procedure 2 setup script or manual alternative.

## Choose services

| Service | Use it for | Why it fits | Portal search term |
|---|---|---|---|
| **Resource group** | Holding everything for your team | You can delete all resources at once after the event. | `Resource groups` |
| **Azure Container Registry (ACR)** | Storing agent container images | It is private. It works with Container Apps and Sandboxes. | `Container registries` |
| **Container Apps Sandboxes** | Running each agent in an isolated environment | A sandbox starts in less than 1 second. It can suspend and resume. It is safe for AI-generated code. You pay nothing when it is stopped. | Go to https://sandboxes.azure.com. In the main portal, search `Container Apps`. |
| **Azure Cosmos DB (NoSQL, serverless)** | Agent state, tasks, and messages as JSON | It is fast and flexible. It does not need a schema. You pay only for what you use. | `Azure Cosmos DB` |
| **Azure Database for PostgreSQL flexible server** | Relational state, queues, SQL queries | It works well if your team knows SQL. It supports vectors with the `pgvector` extension. | `Azure Database for PostgreSQL flexible servers` |
| **Azure Blob Storage** | Datasets, agent output, logs, and shared files | It is cheap and holds large files. Sandboxes can mount it as a volume. | `Storage accounts` |

**Which database?** Pick one to start.
- Choose **Cosmos DB** for simple, flexible agent state.
- Choose **PostgreSQL** if you need joins, transactions, or vector search.

**Rules for all services:**
- Use one **region** for all resources.
- Use **Microsoft Entra authentication and service data-access roles** (Procedure 2 and the instructions below) instead of keys. Assign human-access roles to **Azure Admin**, not individual users.
- Never put keys or passwords in code or in Git.
- Delete the resource group after the event.

## Assign service access to Azure Admin

**Who does this:** Any **Azure Admin** member, using the group's inherited **Owner** role on `hack-rg`. This permits Azure RBAC assignments on `hack-rg` and its child resources, not at subscription scope or on resources elsewhere.

The bootstrap scripts create only the two resource-group role assignments from Procedure 2. Add the service-specific roles below after creating the corresponding services.

For these roles, open the listed scope's **Access control (IAM)** > **Add role assignment**. Choose **User, group, or service principal**, then select **Azure Admin** as the member. Use the group object ID printed by the setup script (or recorded during manual setup) to distinguish it from similarly named groups.

| Service | Role | Scope |
|---|---|---|
| Sandboxes | Container Apps SandboxGroup Data Owner | `hack-rg` resource group; already assigned in Procedure 2 |
| Blob Storage | Storage Blob Data Contributor | Storage account |
| ACR | AcrPush (to push) or AcrPull (to pull) | Registry |

### Cosmos DB for NoSQL: assign the data role with the CLI

Cosmos DB's native data-plane roles cannot be assigned through the portal's **Access control (IAM)**. After creating the Cosmos DB for NoSQL account in `hack-rg`, any **Azure Admin** member runs the following commands in Azure CLI. Sign in and select the trial subscription as shown above, using your assigned member account.

The bootstrap scripts do **not** create this Cosmos DB data-role assignment. Replace `<account>` with the Cosmos DB account name and `<azure-admin-group-object-id>` with the **Azure Admin object ID** printed by the script in Procedure 2 (or recorded during manual setup), not a user's ID or the group's name:

```shell
az cosmosdb sql role assignment create --resource-group hack-rg --account-name "<account>" --role-definition-id "00000000-0000-0000-0000-000000000002" --principal-id "<azure-admin-group-object-id>" --scope "/"
az cosmosdb sql role assignment list --resource-group hack-rg --account-name "<account>" --output table
```

The role is **Cosmos DB Built-in Data Contributor**. Scope `/` means the whole Cosmos DB account, not the Azure subscription. Confirm that the listed assignment has the group's principal ID and this role definition. All five group members use this assignment; do not create five individual assignments. Confirm data access with a member account during the dry run.

This is Cosmos DB-native RBAC, not Azure RBAC. Managing it requires `Microsoft.DocumentDB/databaseAccounts/sqlRoleAssignments/write`, which members inherit through Owner on `hack-rg`.

### Assign access to application managed identities

Any **Azure Admin** member can perform these steps for resources within `hack-rg`:

1. Enable a system-assigned managed identity on the workload, or create and attach a user-assigned managed identity using that service's identity settings. Record the identity's **Object (principal) ID**.
2. Open the **target resource** the application needs to access, such as its storage account or registry. Select **Access control (IAM)** > **Add role assignment** and choose the least-privilege service role needed.
3. For **Assign access to**, choose **Managed identity**, select the workload's identity, and confirm the assignment. Scope access to the target resource rather than all of `hack-rg` whenever possible.
4. For Cosmos DB for NoSQL data access, use the native CLI commands above instead of IAM, replacing the group principal ID with the managed identity's principal ID. Choose the narrowest data role and scope the application needs.

Do not grant workload identities Owner or membership in **Azure Admin**, and do not copy member-user passwords into workloads. If the target resource is outside `hack-rg`, ask its administrator to grant access; the team's resource-group Owner assignment does not extend there.

## Build and push container images

[ACR Tasks are temporarily paused for Azure free credits](https://learn.microsoft.com/azure/container-registry/container-registry-tasks-overview), so `az acr build` may be unavailable on the trial subscription. Instead, use Docker to build an image locally or inside the prepared dev container, then push it to ACR. No cloud build task is needed.

Create your registry first and assign the team **AcrPush** as described above. Sign in with your assigned member account and select the team's subscription. From the directory containing your application's Dockerfile, run these **Bash** commands. Replace `<registry-name>` with the registry's Azure resource name, not its login server:

```bash
registry="<registry-name>"
login_server=$(az acr show --name "$registry" --resource-group hack-rg --query loginServer --output tsv)
image="$login_server/hack-agent:v1"

docker version
docker build --platform linux/amd64 --tag "$image" .
docker image inspect "$image" --format '{{.Os}}/{{.Architecture}}'
az acr login --name "$registry"
docker push "$image"
```

Confirm that the image inspection reports **linux/amd64**, the [architecture required by Azure Container Apps](https://learn.microsoft.com/azure/container-apps/containers). Keep `--platform linux/amd64` on Apple Silicon too; building and running that image uses emulation and can be slower. Use a new image tag for each deployment. Keep credentials and other sensitive files out of the build context with a `.dockerignore` file.

If `docker` is missing or its server is unavailable inside an existing dev container, rebuild it as described in Procedure 2. Docker-in-Docker keeps its images separate from the host daemon, so a host image is not automatically available inside the dev container.

**Warnings:**
- Container Apps Sandboxes need a **Microsoft Entra ID account**. Use the member accounts from Procedure 2, including for the Team Lead. A personal Microsoft account does not work. The free-trial/member-account combination still needs the dry-run check described in Procedures 1 and 2. See https://learn.microsoft.com/azure/container-apps/sandboxes-quickstart-portal.
- The setup scripts in **Procedure 2** request registration of the providers in `scripts\resource-providers.json`, including AKS (`Microsoft.ContainerService`), managed identities, and monitoring/policy dependencies. They do **not** wait for completion. Before creating service resources, confirm their providers show **Registered** using Procedure 2's portal or CLI status check. Manual setup teams must submit the equivalent registrations in Procedure 2, Part A. For older setups, have the **original trial admin** rerun a current setup script with the same arguments (no reuse flag is needed), or register missing providers under **Subscriptions** > your subscription > **Resource providers**. Owner on `hack-rg` does not grant this subscription-level permission.
- The free trial has quotas. Check them early.

**Learn more:**
- Sandboxes: https://learn.microsoft.com/azure/container-apps/sandboxes-overview
- ACR: https://learn.microsoft.com/azure/container-registry/container-registry-get-started-portal
- Cosmos DB: https://learn.microsoft.com/azure/cosmos-db/nosql/quickstart-portal
- Cosmos DB data access: https://learn.microsoft.com/azure/cosmos-db/how-to-connect-role-based-access-control
- Cosmos DB role-assignment commands: https://learn.microsoft.com/cli/azure/cosmosdb/sql/role/assignment
- PostgreSQL: https://learn.microsoft.com/azure/postgresql/configure-maintain/quickstart-create-server
- Blob Storage: https://learn.microsoft.com/azure/storage/blobs/storage-quickstart-blobs-portal
