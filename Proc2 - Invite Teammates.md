# Procedure 2: Create team accounts and assign group access

**Who does this:** The Team Lead or admin who created the Azure free account.

**Before you start, make sure you have:**
- The **Subscription ID** and **Directory (tenant) ID** recorded in Procedure 1.
- Permission to create users and security groups in that tenant: **User Administrator** or **Global Administrator**.
- Permission to assign Azure roles on the subscription: **Owner** or **Role Based Access Control Administrator**, plus permission to create a resource group. The account that created the trial normally has Owner on the subscription.
- Permission to register resource providers on the subscription (`Microsoft.Resources/subscriptions/providers/register/action`), included in subscription **Owner** or **Contributor**. Role Based Access Control Administrator alone is not sufficient. The scripts use the original trial owner's subscription permissions; they do not grant subscription-level roles to the team group.
- A password manager or another approved secure way to record and deliver initial credentials.
- Access to the Azure portal at https://portal.azure.com.

**Important:** Azure subscription roles and Microsoft Entra directory roles are separate. Subscription **Owner** does not by itself give permission to create Entra users. If a directory permission is missing, ask the tenant administrator; do not create a different tenant.

**Account plan:** Create **five new member users** in the Entra tenant associated with the trial subscription. Allocate one account per participant; the Team Lead should use one of these accounts for Sandboxes. These users share the subscription and its free credit. They do not need separate trials. Do not use personal-account guest invitations for this flow.

**Caution:** Keep the original trial-owner account for billing and subscription administration. Do not share that account. Give **Azure Admin** Owner only on **hack-rg**, not on the subscription. Within `hack-rg`, members can delete resources and grant access to others, including managed identities.

## Prepare the CLI environment

Choose either a **local installation** or the **optional dev container**. Docker is not required for running the setup scripts locally.

| Environment | Prerequisites |
|---|---|
| PowerShell on Windows, Linux, or macOS | [PowerShell 7.3 or later](https://learn.microsoft.com/powershell/scripting/install/installing-powershell) (`pwsh`) and [Azure CLI](https://learn.microsoft.com/cli/azure/install-azure-cli) (`az`) on your PATH. No additional PowerShell modules are required. |
| Bash on Linux, macOS, or WSL | Bash 4 or later, Azure CLI, `jq`, and `openssl` on your PATH. macOS's bundled Bash 3.2 is too old; install a current Bash or use PowerShell. With WSL, install `jq` and `openssl` in Linux. Use either native Linux Azure CLI or the Windows Azure CLI available through WSL interoperability; the scripts convert request-file paths for the Windows CLI. |
| Git Bash on Windows | Git Bash, PowerShell 7.3 or later, and Azure CLI. The Bash entry point invokes the sibling PowerShell script so credential files receive Windows ACL protection; `jq` and `openssl` are not needed for this path. |
| Optional Linux dev container | Locally: Docker Desktop with Linux containers, Visual Studio Code, and the [Dev Containers extension](https://marketplace.visualstudio.com/items?itemName=ms-vscode-remote.remote-containers). Open this folder and run **Dev Containers: Reopen in Container**. Alternatively, create a GitHub Codespace from your team's repository; no local Docker installation is needed for Codespaces. |

The `.devcontainer\devcontainer.json` configuration includes **Azure CLI**, **Bicep**, **PowerShell**, **Docker-in-Docker**, and an **SSH server**; `jq` and `openssl` are also available for the Bash script. Azure CLI's `az ad` commands manage Entra users and groups, so no separate Entra CLI is required. The container does not install Node.js or npm packages.

**Rebuild existing containers:** In VS Code, run **Dev Containers: Rebuild Container**; in a Codespace, run **Codespaces: Rebuild Container**. First import any generated credentials into your approved password manager. After rebuilding, run `docker version` in the container terminal and confirm that both client and server information appear.

**Codespaces SSH access:** The `sshd` feature enables connections from the [GitHub CLI](https://cli.github.com/) with `gh codespace ssh --codespace "<codespace-name>"`. Rebuild an existing Codespace before using this feature. Use the authenticated Codespaces connection; do not make the SSH port public.

**Docker requirements:** The Docker-in-Docker feature starts a separate Docker daemon and requests a **privileged** dev container. It does not mount the host Docker socket. The host must allow privileged containers; local users still need Docker Desktop or another compatible container runtime to launch the dev container. Images and build caches consume disk in a Docker data volume. Monitor usage with `docker system df` and remove only images and containers you no longer need, especially on small Codespaces.

Sign in from the environment where you will run the script. Native Linux Azure CLI in WSL has its own sign-in; Windows Azure CLI invoked from WSL uses the Windows CLI's sign-in. Run `command -v az` and `az --version` in WSL to check which CLI is selected. Container sign-ins are separate, and host Azure credentials are not mounted or copied into the dev container. With `--use-device-code`, complete sign-in and MFA in your browser. Do not store passwords or tokens in configuration files.

## Run the team setup script (recommended)

Run **one** of the scripts below instead of the manual provisioning steps in Parts A-D. Use the **original trial-owner account**, with the Azure and Entra permissions listed above. Supply the tenant and subscription IDs from Procedure 1. Replace `westus3` with a region that supports your planned services; check service availability and free-trial quotas first.

| Version | Script |
|---|---|
| Bash | `scripts\bootstrap-team.sh` |
| PowerShell | `scripts\bootstrap-team.ps1` |

Open a local terminal or dev-container terminal at this folder's root. Sign in first, completing MFA, then run your chosen version. Use `pwsh`, not Windows Script Host (`wsh`) or Windows PowerShell 5.1 (`powershell`), for the PowerShell script.

**Bash:**

```shell
az login --tenant "<tenant-id>" --use-device-code
sed -i 's/\r$//' scripts/bootstrap-team.sh
bash scripts/bootstrap-team.sh "<tenant-id>" "<subscription-id>" "westus3"
```

The `sed` step removes Windows CRLF line endings before running the script. On macOS, use `sed -i '' $'s/\r$//' scripts/bootstrap-team.sh` instead.

**PowerShell:**

```powershell
az login --tenant "<tenant-id>" --use-device-code
pwsh -NoProfile -File ./scripts/bootstrap-team.ps1 -TenantId "<tenant-id>" -SubscriptionId "<subscription-id>" -Location "westus3"
```

Both versions discover the tenant's initial `onmicrosoft.com` domain, request registration of the subscription resource providers listed below, create **Azure Admin**, make the signed-in admin its group owner, create **hack-user01** through **hack-user05**, add them as members, create **hack-rg**, and assign **Owner** and **Container Apps SandboxGroup Data Owner** to the group at **hack-rg scope only**. They verify the subscription/tenant, group membership, and role assignments. Provider registration is asynchronous and may still be in progress when setup finishes. They do not grant directory administrator roles, assign service-specific data roles, or remove old subscription-level assignments.

The supplied tenant and subscription IDs select the target; the scripts validate them against your Azure sign-in and display the setup scope without asking you to type the subscription ID again. Review the arguments before running. Each resource has an existence check: if it already exists and passes validation, its creation is skipped. There is no reuse mode to enable. The older `--reuse-existing` / `-ReuseExisting` and `--yes` / `-Yes` flags remain accepted for compatibility but have no effect. Azure subscription ownership does not imply Entra administration rights, and the scripts cannot establish that the signed-in user was historically the trial's creator.

**Credential handling:** A run that creates users writes private, unencrypted JSON records **only for those new users** under `.hackathon-credentials` in the executing user's home directory, outside the workspace (for example, `$HOME/.hackathon-credentials/setup.*` on Linux/macOS or `$HOME\.hackathon-credentials\setup.*` in Windows PowerShell 7). If all five users already exist, no credential directory or files are created. On Linux/macOS, directories use mode `700` and files mode `600`; on Windows, directories and their files use an inheritance-protected ACL granting only the current user access. New users get distinct cryptographically generated initial passwords and must change them at first sign-in. Passwords are not printed or passed as CLI argument values. Import the records into your approved password manager, record each user's assigned participant, and remove the local copies after confirming the import. For container runs, do this before rebuilding: its home directory is not a permanent credential vault. Do not run with CLI debug logging or publish the credential files.

**Reruns:** The original trial owner/admin can rerun the **same command without any reuse flag**. The scripts check the group, each user, `hack-rg`, each membership, each role assignment, and each provider registration independently. Existing valid items are skipped; only missing setup is created or completed. Existing `hack-rg` must have the requested region. Existing user passwords are never reset or recovered, and their credential records are not rewritten; keep the original records. The scripts still reject duplicate group names, unsupported user/group types, unexpected group members, and conditional role assignments that do not match this setup. Failures stop the script without rolling back resources. A `creation-pending` credential record means the request may have succeeded without a response; check Entra before rerunning. Preserve those records and resolve any permission or propagation errors first. Idempotent setup does not grant ordinary participant accounts the Entra or subscription administration permissions needed to run these scripts.

If a WSL run reports **Unable to read JSON request payload**, check that you have the current scripts. Older versions passed a Linux file path directly to Windows Azure CLI; the current versions detect that combination and convert the path with `wslpath`. Do not work around the error by putting the password or JSON body directly into command arguments. After checking any partially created resources, rerun the same command and keep the original credential records.

**After a successful run:** Record the displayed **Azure Admin object ID** for Procedure 3, import the credential records into your password manager, and go directly to **Part E**. Do not repeat Parts A-D. If upgrading an earlier setup, remove the group's old subscription-wide Contributor assignment as described in Part D.

### Subscription resource providers

Both scripts read the same list from `scripts\resource-providers.json` and request provider registration on the **supplied subscription**, not on `hack-rg`. Requests are submitted after the setup preflight checks and before credential files, users, or the resource group are created. Providers already **Registered** or **Registering** are skipped. Missing registrations use `az provider register` **without `--wait` or polling**, so setup continues once Azure accepts the requests. Command errors still stop setup explicitly; an in-progress registration is not an error. Reruns recheck statuses without resubmitting registrations already in progress or resetting users' passwords.

**Before deploying Azure services:** Confirm that the providers needed by your chosen services show **Registered** under **Subscriptions** > your subscription > **Resource providers**. Registration can take several minutes after setup finishes. To check a specific provider from either shell:

```shell
az provider show --namespace "<provider-namespace>" --subscription "<subscription-id>" --query registrationState --output tsv
```

| Purpose | Providers |
|---|---|
| Container Apps and container images | `Microsoft.App`, `Microsoft.ContainerRegistry` |
| Databases and storage | `Microsoft.DBforPostgreSQL`, `Microsoft.DocumentDB`, `Microsoft.Storage` |
| Compute, networking, and managed identities | `Microsoft.Compute`, `Microsoft.Network`, `Microsoft.ManagedIdentity` |
| AI services | `Microsoft.CognitiveServices` |
| AKS | `Microsoft.ContainerService` |
| Logs, monitoring, and AKS policy support | `Microsoft.OperationalInsights`, `Microsoft.Insights`, `Microsoft.Monitor`, `Microsoft.AlertsManagement`, `Microsoft.OperationsManagement`, `Microsoft.PolicyInsights` |
| Originally requested Kubernetes provider | `Microsoft.Kubernetes` (retained from the requested list; this is for Arc-connected clusters, not AKS) |

The additional Kubernetes coverage is for **AKS**, including its managed-identity, monitoring, and policy dependencies. No extra Arc-specific providers are added. Registration alone does not deploy clusters, enable monitoring or policy add-ons, or guarantee free-trial quotas and regional availability. See the [AKS quickstart](https://learn.microsoft.com/azure/aks/learn/quick-kubernetes-deploy-cli#register-resource-providers), [AKS monitoring prerequisites](https://learn.microsoft.com/azure/azure-monitor/containers/kubernetes-monitoring-enable), and [Azure Policy for Kubernetes](https://learn.microsoft.com/azure/governance/policy/concepts/policy-for-kubernetes).

## Part A: Select the subscription's tenant

**Manual alternative:** Parts A-D are for teams not using the setup scripts. If a script completed successfully, skip to **Part E**.

1. Sign in to https://portal.azure.com with the original admin account.
2. Open **Subscriptions** and select the trial subscription. Confirm its **Subscription ID** and **Directory (tenant) ID**.
3. Open **Microsoft Entra ID**. On **Overview**, confirm that the **Tenant ID** matches the subscription's directory ID. If needed, use **Directories + subscriptions** to switch directories.
4. Record the tenant's primary domain, for example `<directory>.onmicrosoft.com`. Create all five accounts and the group below in this tenant, not in a separate tenant.
5. In **Subscriptions** > your trial subscription > **Resource providers**, register each provider from the table above. You can continue identity setup while registration is in progress, but confirm **Registered** status before deploying services in Procedure 3. The scripts submit these subscription-level registration requests automatically, without waiting for completion.

## Part B: Create five member users and record credentials

1. In **Microsoft Entra ID**, select **Users** > **New user** > **Create new user**.
2. Enter a unique **User principal name**, for example `hack-user01`, and select the tenant's domain after `@`.
3. Enter a **Display name**, for example `Hackathon User 01`. Keep **Account enabled** selected.
4. Use **Auto-generate password**. Before leaving the page, securely record the full sign-in name and initial password in the password manager.
5. On **Properties**, confirm that **User type** is **Member**. Require a password change at first sign-in if that option is shown.
6. Select **Review + create**, then **Create**. Do not assign Microsoft Entra administrator roles to these users.
7. Repeat for `hack-user02`, `hack-user03`, `hack-user04`, and `hack-user05`, each with a different generated password.
8. In the secure credential record, map each account to its participant and include the tenant ID and subscription ID.

Use this checklist in the password manager, not in a shared document or Git:

| Account | Full sign-in name | Initial password | Assigned participant |
|---|---|---|---|
| 01 | `hack-user01@<directory>.onmicrosoft.com` | Store in this account's vault entry | Record in vault |
| 02 | `hack-user02@<directory>.onmicrosoft.com` | Store in this account's vault entry | Record in vault |
| 03 | `hack-user03@<directory>.onmicrosoft.com` | Store in this account's vault entry | Record in vault |
| 04 | `hack-user04@<directory>.onmicrosoft.com` | Store in this account's vault entry | Record in vault |
| 05 | `hack-user05@<directory>.onmicrosoft.com` | Store in this account's vault entry | Record in vault |

**Result:** Five tenant-local member accounts exist. No invitation email or invitation acceptance is needed. An `onmicrosoft.com` sign-in name does not automatically include an email mailbox.

## Part C: Create the Azure Admin security group

1. In **Microsoft Entra ID**, select **Groups** > **All groups** > **New group**.
2. Set **Group type** to **Security**.
3. Set **Group name** to **Azure Admin** and **Membership type** to **Assigned**.
4. Leave **Microsoft Entra roles can be assigned to the group** set to **No**, if shown. This group is for Azure resource access, not Entra directory administrator roles; a role-assignable group and premium licensing are not needed.
5. Under **Owners**, select the admin account responsible for maintaining the group.
6. Under **Members**, select all five new member users. An owner is not automatically a member.
7. Select **Create**.
8. Open the group. Confirm all five users appear under **Members**. Copy its **Object ID** and record it as `Azure Admin group object ID` for Procedure 3.

**Result:** Team access can now be managed by adding or removing group members. The name **Azure Admin** grants no permissions on its own.

## Part D: Create hack-rg, then assign Azure roles to the group

Use the original admin account for these steps. Assign roles to **Azure Admin**, not separately to the five users.

**Order matters:** Create **hack-rg** here before assigning its Owner and SandboxGroup Data Owner roles. Procedure 3 reuses this resource group; do not wait until Procedure 3 to create it.

1. Choose a region that supports the services you plan to use in Procedure 3, including Sandboxes. Check availability and free-trial quotas. Open **Resource groups** > **Create**. Select the trial subscription, name the resource group **hack-rg**, and choose that region. Select **Review + create**, then **Create**, and wait for creation to finish. If it already exists, confirm its subscription and region instead.
2. Open **Resource groups** > **hack-rg** > **Access control (IAM)** > **Add** > **Add role assignment**.
3. Select **Owner** (under **Privileged administrator roles**, if shown), then **Next**.
4. For **Assign access to**, select **User, group, or service principal**. Select **Select members**, search for **Azure Admin**, and select the group. Check its object ID if multiple results have the same name.
5. Select **Select**. If an assignment conditions step appears, choose **Allow user to assign all roles (highly privileged)** so team members can create the managed-identity role assignments needed within `hack-rg`. Select **Review + assign** and confirm the assignment.
6. Open **Resource groups** > **hack-rg** > **Access control (IAM)** and repeat the role-assignment steps for **Container Apps SandboxGroup Data Owner**, selecting **Azure Admin** as the member.
7. Confirm these assignments on the respective **Role assignments** tabs:

| Assignee | Role | Scope |
|---|---|---|
| Azure Admin | Owner | `hack-rg` resource group |
| Azure Admin | Container Apps SandboxGroup Data Owner | `hack-rg` resource group |

**Why two roles?** Owner lets members manage resources and create Azure RBAC role assignments at `hack-rg` or its child resources, including assignments to managed identities. Owner does not itself grant sandbox data access. All five members also need SandboxGroup Data Owner through the group; do not rely on an automatic role assignment to the person who creates a sandbox group.

**Scope:** Both roles are assigned on `hack-rg`. Team members cannot use these assignments to manage access elsewhere in the subscription or administer Entra users and groups. The original trial admin registers providers during scripted setup or manual Part A; any later subscription-level tasks still require that admin. If you followed an earlier version of this procedure, remove the group's subscription-wide Contributor assignment after verifying Owner access on `hack-rg`.

As services are created in Procedure 3, any **Azure Admin** member can assign the additional human-access roles to the group on resources within `hack-rg`. Members can also grant each application's managed identity its own least-privilege roles on the resources it needs. Do not add application identities to this human admin group.

## Part E: Deliver credentials and check access

1. Securely give each participant only their assigned sign-in name and initial password, plus the tenant ID and subscription ID. Do not send all five passwords to the whole team.
2. Each participant opens a private browser window, goes to https://portal.azure.com, and signs in with the new `onmicrosoft.com` account, not their personal account.
3. Each participant changes the initial password when prompted and completes multifactor authentication (MFA) registration. Azure requires MFA for portal sign-ins and applicable CLI operations. Do not disable it.
4. If the wrong directory is shown, use **Directories + subscriptions** to switch to the recorded tenant. Open **Subscriptions** and confirm the trial subscription is visible.
5. In `hack-rg` > **Access control (IAM)** > **Check access**, the admin checks each member's access and confirms the two roles are inherited through **Azure Admin**.
6. During the December 11 dry run, have each participant sign in to https://sandboxes.azure.com with their member account and create or use a sandbox in `hack-rg`, following the [portal quickstart](https://learn.microsoft.com/azure/container-apps/sandboxes-quickstart-portal).

**Result:** Five member users receive access through one security group. The member-account/free-trial Sandboxes flow remains pending end-to-end confirmation in the dry run.

## If you have a problem

- If you cannot create users or the group, check your **Microsoft Entra directory role**, not just your subscription role.
- If **Add role assignment** is unavailable, use an account with **Owner** or **Role Based Access Control Administrator** at that scope. Contributor is not sufficient.
- If provider registration fails, check the named provider's status under **Subscriptions** > your subscription > **Resource providers** and the original admin's subscription-level registration permissions. Resolve permission, policy, or service-availability errors, then rerun the same command; existing team identities are reused automatically. The scripts do not silently skip failed registrations.
- If only the first provider is listed when using Windows Azure CLI from WSL, update the Bash script and rerun the same command. The script now iterates over an in-memory array so the CLI cannot consume the remaining provider list through standard input. Every provider should produce a status or registration-request message.
- If a participant cannot see the subscription or `hack-rg`, confirm their full sign-in name, tenant, group membership, and the group's Owner assignment on `hack-rg`. Check portal subscription filters. Allow time for access changes to propagate, then sign out and back in.
- If sandbox operations return `403`, check the group's **Container Apps SandboxGroup Data Owner** assignment on `hack-rg` and confirm the sandbox group is in that resource group.
- If a personal-account error appears, sign out and use the new member account. If the free-trial/member-account flow still fails, record the error without credentials and escalate to the event organizers.
- If an initial password is lost, the admin resets that user's password and delivers the replacement securely. Do not share another user's account.

## After the event

Delete the Azure resources as described in Procedure 3. Deleting `hack-rg` also removes role assignments scoped to it and its child resources, but does not delete Entra users or the group. The directory admin must separately disable or delete the five temporary users and **Azure Admin** group when no longer needed. The subscription admin must also remove any leftover subscription-level assignments from earlier setup. Remove obsolete initial passwords from the vault; retain the original trial-owner account for billing cleanup.

## More information

- Create member users: https://learn.microsoft.com/entra/fundamentals/how-to-create-delete-users
- Create security groups: https://learn.microsoft.com/entra/fundamentals/how-to-manage-groups
- Assign Azure roles in the portal: https://learn.microsoft.com/azure/role-based-access-control/role-assignments-portal
- Azure built-in roles: https://learn.microsoft.com/azure/role-based-access-control/built-in-roles
- Switch directories: https://learn.microsoft.com/azure/azure-portal/set-preferences#switch-and-manage-directories
- Mandatory MFA: https://learn.microsoft.com/entra/identity/authentication/concept-mandatory-multifactor-authentication
