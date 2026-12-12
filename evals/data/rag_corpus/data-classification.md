# Data Classification Standard

The agency classifies information into four levels: Public, Internal, Confidential and Secret.

- **Public**: approved for release to anyone, for example published reports and press releases.
- **Internal**: for staff only, for example internal procedures and the staff directory. This is the default level when no label is applied.
- **Confidential**: personal data, contracts and financial data. Must be encrypted at rest with AES-256 and in transit with TLS 1.2 or higher. May be shared externally only under a signed non-disclosure agreement.
- **Secret**: national security or highly sensitive data. May only be stored on the agency's isolated network and must never be entered into AI tools, including approved internal chatbots.

## Labelling
Every email and document must carry a sensitivity label in Outlook and Office. Documents without a label are treated as Internal.

## Retention
Financial records are retained for 7 years, HR records for 5 years after an employee leaves, and email for 3 years.
