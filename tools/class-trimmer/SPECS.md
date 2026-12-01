# Class Trimmer Tool

## Table of contents
- Introduction
- Goals
- Requirements
- File trimming example
  - Unedited Trimming timestamps
  - Edited sections
- Increase audibility of audience questions
- Trimming Sample 1
- Trimming Sample 2
  - Explanation of the recording, non-relevant parts and the live recordings

## Introduction
You are working with live recordings of classes, seminars, workshops and other events. These recordings are from the morning/evening programs in ISKCON temples or at festivals and venues. The recording topics are based on Vaisnava literature like the Bhagavad-gita, Srimad-bhagavatam and others by A.C. Bhaktivedante Swami Prabhupada (BBT) and other acaryas (guru’s). Most recordings contain sanskrit verses. The Vedabase https://vedabase.io/en/ provides access to all the books that are discussed in these recordings. The Class Trimmer will determine what sections are available in the recording and edit them to our editing standards.

## Goals
The class trimmer will determine the sections of each recording and their timestamps. Next it will trim out the unwanted sections. After trimming it will also increase the audibility of the audience questions. The file trimming example below provides an example of the timestamps that need to be discovered. Afterwards the unwanted sections should be trimmed. 

## Requirements
- Use @docs/references/editing-standard.md
- Use @docs/references/recording-common-phrases.md
- Use @docs/references/verse-structure.md
- Use the transcriptions/<file> for this recording

## File trimming example
file: sample-files/2011-08-20_KKS_SB-1-19-31_fi.mp3
Warning: The timestamps below describe **only this example**; Other recordings will have different timestamps.

### Unedited Trimming timestamps

11:44:122 - Kirtan (singing) ends (Kirtan will be split by the kirtan-splitter tool eventually)
11:44:122 - 11:53:666 background ambience - TRIM
11:53:666 - 12:16:034 "Om namo bhagavate vasudeva ajam" - TRIM
12:16:034 - 12:23:478 Book and verse introdction - "First canto, chapter nine ..." (So this is a srimad Bhagavatam class) - KEEP
12:29 - 12:54 Background - TRIM
12:54 - 13:32 1x sanskrit verse by speaker - KEEP
13:32 - 17:32 Repeated sanskrit verse - TRIM
17:32 - 18:46 Synonyms - KEEP
18:46 - 19:05 English verse translation - KEEP
19:05 - 20:25 Purport - KEEP
20:25 - 21:15 Oblations - "Om ajnana timeranda shaj" - TRIM
21:15 - 01:43:33 Explanation and discussion and audience questions (the actual class) - KEEP

### Edited sections
When the file example is edited these sections should remain

- Book and verse introdction - "First canto, chapter nine ..."
- 1x sanskrit verse by speaker
- Synonyms
- English verse translation
- Purport
- Explanation and discussion of the purport (the actual class)

## Increase audibility of audience questions
Usually after the verse discussion is over the speaker will inquire from the audience if there are questions about his class. The gain level of those questions is usually much lower compared to the speaker. The goals is to increase the gain level of the questions to the same level as the speaker to make it more audible.

## Where a recording ends
Decided 2026-12-01 on a talk that ends in applause (`2012-01-02_KKS_CC-Talk_Simhachalam_de.mp3`): "Srila Prabhupada ki jaya" at 01:01:48.933 closes it, and the recording should end at 01:01:51.562 (times on the original, kirtan included).

- Words that Whisper writes over applause, noise or silence are not talk. Applause is never speech.
- The recording ends 1 to 2 seconds after the last real talk or closing call.
- Each part of a recording is recognised by its own evidence; any part may be missing.

## Implementation notes
Built in two steps (decided 2026-11-30). Step one trims the sections above; the audience-question gain is step two. The decisions (when it cuts on its own, where the result is saved, how a trim is undone) are in SPEC.md section 4, Class-trimmer.

- The finding rules and the second listening are described in SPEC.md section 4; the code is `anchors.py` (rules), `listen.py` (short pieces cut at pauses) and `sections.py` (assembly).
- Tuning data: reviewed times only, in `tests/fixtures/golden.yaml` (`class_trimmer`, `class_trimmer_ending`). Transcripts and audio are private and never committed.
- The golden standard is the Oslo class SB 1.19.31: it has every regular part.
- Not covered yet: a filename that names only the first verse of a recording that chants a later one; classes whose opening is not in English; whisper.cpp (Windows) for the second listening is untested and slow, because the model is loaded for every piece.

## Trimming Sample 1

File: File: trimming-samples/HH Kadamba Kanana Swami - SB 3.6.6 - Sweden - 27_8_15.mp3

### Timestamps
Timestamps (this is the original file that includes the kirtan, The Kirtan splitter would have already cut it).

2:28:562 - Kirtan ends
2:30.847 - Om namo bhagavate vasudeva ajam
2:56:517 - Srimad bhagavatam canto 3, chapter 3, text number 6
3:03:024 - Chanting of the verse
3:29:091 - 2nd chanting of the verse
3:56:247 - 3rd chanting of the verse
4:22:132 - Response from audience
6:42:080 - Synonyms start
7:44:888 - English verse translation
7:57:791 - Purport
8:59:036 - Oblations - "Om ajnana timeranda shaj"
10:43:186 - Oblations end
10:50:079 - Start of the class and Explanation
55:12:648 - Any questions or comments
1:15:01:774 - Srila Prabhupada ki jaya (end of the class)

## Trimming Sample 2
File: trimming-samples/2008-01-04-2.mp3

### Timestamps
Timestamps (this is the original file that includes the kirtan, The Kirtan splitter would have already cut it).

28:19:891 - Kirtan ends
28:52:799 - Om namo Bhagavate
29:19:686 - Bhagavad-gita as it is, second chapter, text fifty-one
29:26.158 - 1st Chanting of the verse
29:40:891 - Translation
30:03:336 - Purport
32:39:520 - Oblations - "Om ajnana timeranda shaj"
33:17:054 - Oblations end
33:18:834 - Start of the class and Explanation
1:07:33:412 - First question
1:39:35:654 - End of class - Thank you very much, Srila Prabhupada ki jaya

#### Explanation of the recording, non-relevant parts and the live recordings

- Live recordings are always unique but a class does have a structure
- The speaker can skip common parts due to time constraints
- In between parts (for example after the kirtan) there can be non-relevant parts.
During those moment the speaker might look for the book, instruments are put away, etc. So sound is recorded but its not relevant. Technically this can only be determined manually with 100% accuracy. 

Here are examples of non relevant parts:
- After the kirten > The instruments are put away, Speaker looks for the book, audience is noisy until the speaker start with "Om namo bhagavate vasudeva ajam" or "Jaya jaya sri caitanya"
- After "Om namo bhagavate vasudeva ajam" or "Jaya jaya sri caitanya" and before "Reading from"
there might be a short non-relevant part.

And this applies to all the transitions between the important parts. Look at the section "### Unedited Trimming timestamps" for a full overview of all the parts that could exist.