# PawPal Sentinel privacy policy

PawPal Sentinel is a personal portfolio project: a pet-care scheduler with an
AI schedule reviewer. This page explains what the hosted demo does with your
information.

## What is saved

When you sign in with Google, PawPal saves:

- your owner name and daily availability,
- your pets and their tasks,
- a count of how many AI reviews you requested each day (used only to enforce
  daily limits; these counts are deleted automatically after a week).

All of it is stored under an anonymous account ID that Google provides. Your
email address is not stored in PawPal's database. Your name and email are
shown to you in the app (for example "Signed in as ...") during your session
but are not saved with your data.

Data is kept in a hosted Postgres database (Neon) until you delete it.

## What the AI sees

Only when you click **Generate AI Review**, the following is sent to the AI
provider (Google Gemini) to check your schedule: your owner name, pet names,
and each task's name, type, time, duration, priority and flexibility.

Task notes and your pets' food and medication details are **never** sent.

The AI provider processes that data under its own terms. On Gemini's free
tier, Google may use submitted content to improve its products, so please
don't put sensitive personal or medical details in names or notes.

## What is not done

- No advertising, tracking or analytics. Streamlit's usage statistics are
  turned off for this app.
- Your data is not sold or shared with anyone else.

## Your control

**Delete my data** in the app's sidebar permanently removes your profile,
pets and tasks. Signing out removes your sign-in from the browser.

## Questions

Open an issue on this project's GitHub repository.
