# Candidate privacy notice & consent — DRAFT for legal

> **Status: draft for review by Interfile legal / the Information Officer.**
> Placeholders in [SQUARE BRACKETS] need confirming. This covers the
> recruitment-screening platform specifically; align it with Interfile's
> master employee/applicant privacy notice rather than letting the two diverge.
> Not legal advice.

---

## Recruitment Privacy Notice

**Who is processing your information**
Internet Filing (Pty) Ltd t/a Interfile ("Interfile"), [registration number],
part of Harris Computer. Information Officer: [name], [email], [phone].
[Address], South Africa.

**What this notice covers**
How we handle your personal information when you apply for a role with us and
during our selection process, including where we use software with artificial
intelligence (AI) assistance to help us screen and assess applications.

**What we collect and when**

| Stage | Information |
|---|---|
| Application | Your CV and any documents you send us: contact details, ID number, work history, qualifications, references, and anything else you choose to include. |
| Screening | An assessment of your application against the requirements of the role, produced with AI assistance and reviewed by our team. |
| Interviews | If you consent, an audio recording of your interview(s) and a written transcript. If you do not consent, the panel works from written notes only. |
| Assessment | The results of an OAD Survey (a work-behaviour questionnaire) administered through Harris, if the role requires one. |
| Throughout | Notes, correspondence, and the decisions made at each stage with the reasons for them. |

**Why we process it (purpose)**
To assess your suitability for the role you applied for, to conduct a fair and
consistent selection process, to keep records that let us explain and defend our
decisions, and to meet our obligations under the Employment Equity Act and other
law.

**Our lawful basis**
Processing your application is necessary to take steps at your request prior to
entering a contract, and for our legitimate interest in running a fair and
efficient recruitment process. Interview **recording** is done only with your
**consent**, which you can decline or withdraw without affecting your application.
[Confirm basis for the OAD Survey — consent, given at the point the candidate
completes it.]

**How AI is used — and how it is not**
Software using AI reads your application and the other information above and
produces a structured assessment against the role's published requirements, with
the specific parts of your documents each point is based on. This is
**decision-support only**. Every decision to advance, decline or appoint a
candidate is made by a named Interfile manager, who reviews the underlying
evidence. No decision about you is made solely by automated means.
To reduce bias, your name and contact details are removed before the AI assesses
your application.

**Where your information is stored**
On Interfile-controlled infrastructure in South Africa. [When the platform moves
to cloud hosting: in the Microsoft Azure South Africa North region.]

**Cross-border processing**
To produce the assessment, a version of your application **with your name, ID
number, contact details and address removed** is sent to our AI provider,
Anthropic, whose service operates outside South Africa. This is done under a
data-processing agreement that prohibits the provider from retaining or training
on the text. Your original documents, any recordings, and your identifiable
record never leave South Africa.

**How long we keep it**

| If you are not appointed | We keep your CV and documents for [12 months], and a record of the assessment and the decision (with your personal documents removed) for [3 years], then delete them. |
| If you are appointed | Your recruitment record becomes part of your employee file. |
| Interview audio | Deleted once the transcript has been checked. |

[These periods are subject to legal sign-off.]

**Your rights**
You may ask us to confirm what information we hold about you, to correct it, or to
delete it. We will honour a deletion request except for the minimal record of the
assessment and decision that we need to keep to defend the fairness of our
process, which we will explain to you. You may lodge a complaint with the
Information Regulator (South Africa): [enquiries@inforegulator.org.za /
POPIAComplaints@inforegulator.org.za].

**Contact**
[Information Officer name], [email], [phone].

---

## Consent — interview recording and AI-assisted assessment

Presented at application, and again before each interview. Recorded against the
candidate as a `consent_acceptance` record (timestamp, version of this text).

> I have read the Recruitment Privacy Notice.
>
> ☐ I consent to my interview(s) being audio-recorded and transcribed for the
> purposes described.
> _(You may decline. If you decline, your interview will not be recorded and your
> application is not affected.)_
>
> ☐ I understand that AI-assisted software is used to help assess my application,
> that my name and contact details are removed before this happens, and that
> every decision about my application is made by an Interfile manager, not by
> software.
>
> Name: ______________________  Date: ____________  Signature / acceptance: ______

---

## Notes for the build

- Store the **version** of the notice and consent text the candidate accepted,
  not just a boolean. If the text changes, re-consent.
- "Decline to record" must be a real, working path — the interview stage handles
  a candidate with no `transcript_*` document and the panel scoresheet only.
- Withdrawal of consent after the fact triggers deletion of the audio and
  transcript under the retention rules, keeping the panel's own notes.
- Surface the Information Regulator complaint route in the candidate-facing UI,
  not only in this document.
