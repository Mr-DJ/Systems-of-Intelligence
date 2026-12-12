# Procedure 1: Sign up for a free Azure account

**Before you start, make sure you have:**
- A Microsoft account (for example, Outlook.com or Hotmail). To make one, go to https://account.microsoft.com.
- A phone number that can receive a text message or call.
- A supported credit card or debit card, not a prepaid or virtual card. Microsoft uses the card to verify your identity. Supported payment methods vary by country or region.

**Caution:** Use a different card or account only if the first one fails. Each person can have only one free trial.

**Note:** The card is not charged unless you upgrade to a paid account. Free credit expires after 30 days.

## Steps

1. Open a web browser.
2. Go to https://azure.microsoft.com/free.
3. Select **Try Azure for free**.
4. Sign in with your Microsoft account. If you do not have an account, select **Create one**.
5. Complete the **Profile** page. Enter your country or region, name, email address, and phone number. Choose the country or region that matches your card's billing address.
6. Select **Next**.
7. Enter the code that Microsoft sends to your phone.
8. Complete the **Identity verification by card** page. Enter your card details.
9. Read the agreement and privacy statement. Select the check box to agree.
10. Select **Sign up**.
11. Wait for Azure to create your account. This can take a few minutes.
12. Go to https://portal.azure.com.
13. Make sure that you can see the Azure portal home page.
14. In the search bar, type **Subscriptions**. Select **Subscriptions**.
15. Make sure that you see your trial subscription with the status **Active**. Its name might be **Azure subscription 1**.
16. Open the subscription's **Overview** or **Properties** page. Record its **Subscription ID** and **Directory (tenant) ID** for the team setup in Procedure 2.

**Result:** Your free Azure account is ready. Continue to **Procedure 2: Run the team setup script (recommended)**. Use the original trial-owner account to run either `scripts\bootstrap-team.sh` or `scripts\bootstrap-team.ps1` with the tenant and subscription IDs recorded above. The script registers subscription resource providers and creates the team member accounts, Azure Admin group, `hack-rg`, and its initial role assignments. Use the resulting member accounts, not the personal trial-owner sign-in, for Sandboxes.

## If you have a problem

- If the card check fails, make sure that the name, address, and country or region match your card statement. Do not use a prepaid or virtual card. Then try again.
- If the sign-up page says you are not eligible, you can have only one free trial for each person. Ask your Team Lead to create the account instead.
- If you are a student, you can use Azure for Students. Go to https://azure.microsoft.com/free/students.

## More information

- Free account FAQ: https://azure.microsoft.com/free/free-account-faq
- How to avoid unwanted charges: https://learn.microsoft.com/azure/cost-management-billing/manage/avoid-charges-free-account
- Sign-up troubleshooting: https://learn.microsoft.com/azure/cost-management-billing/troubleshoot-subscription/troubleshoot-azure-sign-up
- Sandboxes account requirements: https://learn.microsoft.com/azure/container-apps/sandboxes-quickstart-portal
