# Data Processing Agreement (template)

**Draft. Not yet in force.** Written by an agent, not legal advice. Have counsel review it before signing.
Not published on the site; sent on request (LEG-002).

Between **[customer legal name]** (the Controller) and **[to be confirmed: our legal entity]** (the Processor),
effective **[date]**.

## 1. Subject matter and duration

The Processor processes personal data to provide XLR8 FLO under the Terms of Service, for as long as the Controller
uses the service and for the retention periods in section 8.

## 2. Nature and purpose

Hosting, storing and displaying the Controller's project, approval, purchasing and vendor records; sending
notifications and purchase orders; security logging; backup and recovery.

## 3. Data subjects and categories

- Data subjects: the Controller's users and invitees; vendor contacts; anyone named in records or attachments.
- Categories: name, email address, telephone number, shortened IP address, user agent, activity records, tax
  identifiers and bank details of vendors, free text and attachments.
- No special categories of data are intended. The Controller will not upload them.

## 4. Processor obligations

The Processor will:

1. process personal data only on the Controller's documented instructions, including the use of the service;
2. ensure people with access are bound by confidentiality;
3. apply the security measures in section 6;
4. help the Controller answer data subject requests and meet its security, breach and impact-assessment duties;
5. tell the Controller if an instruction appears to break data protection law.

## 5. Subprocessors

The Controller authorises the subprocessors published at `/subprocessors`. The Processor will give notice of a new
subprocessor **[to be confirmed: notice period]** before it starts, and the Controller may object and end the service.
The Processor remains responsible for them and binds them to equivalent obligations.

## 6. Security measures

Encryption in transit; tenant isolation enforced in the application and the database; role-based access; two-step
verification; append-only audit log; encrypted database backups. The self-assessment is in `docs/security/asvs-l2.md`.

## 7. Personal data breaches

The Processor will email the Controller's administrators within 72 hours of confirming an incident that affects the
Controller's data, say what is known and what is being done, and follow up.

## 8. Return, deletion and retention

- The Controller can export its business data and attachments in documented formats; export files are kept 7 days.
- A suspended organization keeps read and export access for 30 days by default.
- After that period access ends and the data is archived. The Processor does not delete an organization because it is
  suspended or inactive.
- The Processor deletes an organization on the Controller's verified written request, or when the law requires it.
- On deletion, financial and audit records are de-identified and kept for 8 years by default; a legal hold blocks
  deletion.
- Database backups expire after 30 days (daily) and 365 days (monthly). Backup copies of attachments
  and imported files expire after 365 days. Deleted data can stay in backups until the copy that holds it expires.

## 9. Audit

The Processor will make available the information needed to show compliance, and allow an audit on reasonable notice
**[to be confirmed: frequency and cost]**.

## 10. International transfers

Data is processed in the United States and in the regions shown at `/subprocessors`. Transfer mechanism:
**[to be confirmed]**.

## 11. Liability, governing law

**[to be confirmed]**

Signed for the Controller: ________  Signed for the Processor: ________
