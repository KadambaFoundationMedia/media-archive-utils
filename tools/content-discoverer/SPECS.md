# Content Discoverer Tool

## Table of contents
- Goals
- Requirements
- Generating topics
- Generate a description
  - Youtube description footer
- Generating a title

## Goals
- Generate one or more topics that describe the class
- Generate a description for youtube
- Generate a short title for the filename

The transcription file should be used to maximize performance. The topic(s) (genre), and file title, should accurately describe the main topics discussed. And the description should also follow those topics again.

## Requirements
- Use the /transcriptions/<file> for the transcription created by the class-discoverer tool
- Determine the main topics discussed in the class. 
  - Determine 1 or more main topics, but no more than 5
  - Use the matching verse from vedabase.io to discover topics
  - A topic can never be more than 2 words
  - A topic can never be too general or broad (the Settings list "Broad themes" is never used)
  - Use as few topics as the content needs; every topic must be covered by the description
  - The topics must be added to the `themes` column of the media table on Baserow, separated by a comma and a space (e.g. `Krishna Prema, Kali Yuga`)
  - Existing themes are never overwritten; a difference is proposed for review (see @SPEC.md section 6)
- Generate a summary description for Youtube (the recording's type, verse, date and place in natural language, worded and placed differently in every description, never one fixed opening sentence; names spelled as in the Sanskrit glossary)
   - Always add our Youtube footer to each description
   - the complete description must be added to the media table on Baserow
- Generate a short and conscise title that describes the class best
   - The title must be added to the filename
   - The title must not be too general and should include the topics if possible
   - The title should be short and can be summarised

## Generating topics
During the class the speaker will touch upon certain topics from the scripture verse being discussed. The actual verse and the chapter usually sets the tone for the whole class. When the scripture and verse is determined (by the class-discoverer tool or from the filename) it can be matched to the vedabase.io which is our authoritative source of scriptures by A.C. Bhaktivedanta Swami Prabhupada.

For example the file 'sample-files/2012/Radhadesh Jan 2012/2012-01-22_KKS_CC-Madhya-20-154_Radhadesh_be.mp3' has the scripture type and verse set to "CC Madhya-lila 20.154". This can be found on vedabase.io: "https://vedabase.io/en/library/cc/madhya/20/154/". This verse does not have a purport so the transcription must be reviewed to determine the topics.

## Generate a description
The class should be summarised as a description that is about 2-3 paragraphs long. The description must be interesting and captivating, but it must reflect the topics that were generated previously.

### Youtube description footer (Always include)
The footer is edited in the Settings page (block "Content discoverer", field "YouTube footer"); this text is the starting point (`docs/references/youtube-footer.txt`). `{year}` is the current year.

For more information about Kadamba Kanana Swami and the Kadamba Foundation visit
https://kadambafoundation.com

If you like to support the Kadamba Foundation so they can continue publishing media and support African preaching projects in South Africa, go here
https://kadambafoundation.com/donations

Looking to buy music and books by Kadamba Kanana Swami?
Get them here: https://www.kksblog.com/shop

Copyrights ℗ & © <current year> Kadamba Foundation – Amsterdam, The Netherlands
All music and videos are the property of Kadamba Foundation

## The split kirtan
When the class has a kirtan that the Kirtan splitter cut off, the content discoverer adds the class to that kirtan's title (`Jaya-radha-madhava - Class on BG 2.51`), also in Baserow (SPEC.md section 4).

## Generating a title
Generated titles are in title case (see SPEC.md section 4) and must be grammatically correct English that makes sense on its own.

The title should summarise the main point of the class. It should be enticing and not too general. The main point of the class is one of the generated topics


## Decisions (Edwin, 2026-11-24; the full text is in SPEC.md section 4)
- The Claude API writes the text through the pluggable LLM provider; a local model may follow later behind the same interface.
- The first 20 results are reviewed on the file page, then the tool works alone. A different existing value in Baserow always goes to review.
- Only a class with a verse gets the title in its filename. A recording without a verse keeps its name.
- The footer is `docs/references/youtube-footer.txt` (`{year}` or `<current year>` is the current year).

- **Overwrite existing Baserow values** (Settings, on by default; decided 2026-11-29): themes and description replace what Baserow has, only while the Baserow writes switch is on, with no review for it. Off: a different existing value goes to review.
