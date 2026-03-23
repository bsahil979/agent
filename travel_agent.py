import os
import json
import datetime
import dateparser
import requests
import pickle
import wikipedia
from dotenv import load_dotenv

# Google Calendar Auth
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from google.auth.transport.requests import Request
from googleapiclient.discovery import build

# ==========================================
# Configuration
# ==========================================
load_dotenv()
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "your-openrouter-api-key")
SCOPES = ['https://www.googleapis.com/auth/calendar']
CREDENTIALS_FILE = 'credentials.json'
TOKEN_FILE = 'token.pickle'
MODEL = "openai/gpt-4o-mini"

# ==========================================
# Google Calendar Authentication
# ==========================================
def get_calendar_service():
    creds = None
    if os.path.exists(TOKEN_FILE):
        with open(TOKEN_FILE, 'rb') as token:
            creds = pickle.load(token)
            
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not os.path.exists(CREDENTIALS_FILE):
                raise FileNotFoundError(f"Missing '{CREDENTIALS_FILE}'. Download from Google Cloud Console.")
            flow = InstalledAppFlow.from_client_secrets_file(CREDENTIALS_FILE, SCOPES)
            creds = flow.run_local_server(port=0)
        with open(TOKEN_FILE, 'wb') as token:
            pickle.dump(creds, token)
            
    service = build('calendar', 'v3', credentials=creds)
    return service

# ==========================================
# Tools
# ==========================================
def search_wikipedia(query):
    try:
        return wikipedia.summary(query, sentences=4)
    except wikipedia.exceptions.DisambiguationError as e:
        return f"Query too broad. Options: {e.options[:5]}"
    except wikipedia.exceptions.PageError:
        return f"No page found for '{query}'."
    except Exception as e:
        return f"Error connecting to Wikipedia: {str(e)}"

def calculator(expression):
    try:
        allowed_chars = "0123456789+-*/(). "
        clean_expr = ''.join(c for c in str(expression) if c in allowed_chars)
        return str(eval(clean_expr))
    except Exception as e:
        return f"Error evaluating expression: {str(e)}"

def save_file(filename, content):
    try:
        with open(filename, "w", encoding="utf-8") as f:
            f.write(content)
        return f"Successfully saved Itinerary to {filename}."
    except Exception as e:
        return f"Error saving file: {str(e)}"

def parse_time(time_string):
    parsed_date = dateparser.parse(time_string, settings={'TIMEZONE': 'UTC', 'RETURN_AS_TIMEZONE_AWARE': True})
    if not parsed_date:
        return "Error: Could not parse time string."
    return parsed_date.isoformat()

def schedule_meeting(service, title, start_time, end_time, description=""):
    try:
        # Search for upcoming events with the exact same title to prevent duplicates
        now = datetime.datetime.utcnow().isoformat() + 'Z'
        events_result = service.events().list(calendarId='primary', timeMin=now, maxResults=50, singleEvents=True, orderBy='startTime').execute()
        events = events_result.get('items', [])
        
        for existing_event in events:
            if existing_event.get('summary') == title:
                service.events().delete(calendarId='primary', eventId=existing_event['id']).execute()
                
        # Insert the new event
        event = {
            'summary': title,
            'description': description,
            'start': {'dateTime': start_time, 'timeZone': 'UTC'},
            'end': {'dateTime': end_time, 'timeZone': 'UTC'},
        }
        event = service.events().insert(calendarId='primary', body=event).execute()
        return f"Scheduled successfully (removed previous duplicates)! Event Link: {event.get('htmlLink')}"
    except Exception as e:
        return f"Error scheduling to Google Calendar: {str(e)}"

def delete_calendar_event(service, title):
    try:
        now = datetime.datetime.utcnow().isoformat() + 'Z'
        events_result = service.events().list(calendarId='primary', timeMin=now, maxResults=50, singleEvents=True, orderBy='startTime').execute()
        events = events_result.get('items', [])
        deleted_count = 0
        for existing_event in events:
            if existing_event.get('summary') == title:
                service.events().delete(calendarId='primary', eventId=existing_event['id']).execute()
                deleted_count += 1
        if deleted_count > 0:
            return f"Successfully deleted {deleted_count} event(s) named '{title}'."
        return f"No upcoming events found with title '{title}'."
    except Exception as e:
        return f"Error deleting event: {str(e)}"

# ==========================================
# LLM & Agent Core
# ==========================================
def call_llm(prompt, stop_sequences=None):
    headers = {
        "Authorization": f"Bearer {OPENROUTER_API_KEY}",
        "Content-Type": "application/json"
    }
    data = {"model": MODEL, "messages": [{"role": "user", "content": prompt}], "temperature": 0.0}
    if stop_sequences:
        data["stop"] = stop_sequences
    try:
        response = requests.post("https://openrouter.ai/api/v1/chat/completions", headers=headers, json=data)
        response.raise_for_status()
        return response.json()['choices'][0]['message']['content']
    except Exception as e:
        return f"Error calling LLM: {str(e)}"

class TravelAgent:
    def __init__(self, service):
        self.service = service
        self.system_prompt = f"""You are the ultimate AI Travel Planning Agent. You plan incredible itineraries and act autonomously.
Today's exact date and time is: {datetime.datetime.now().isoformat()}

You have access to EXACTLY 6 powerful tools. You must use them step-by-step to fulfill the user's travel plans:
1. search_wikipedia: Research famous places to visit. Input: {{"query": "Goa tourist places"}}
2. calculator: Calculate estimated budgets for the trip. Input: {{"expression": "5000 * 3"}}
3. save_file: Save the final detailed itinerary to a file. Input: {{"filename": "Goa_Itinerary.md", "content": "..."}}
4. parse_time: Extracts ISO 8601 formatting from natural language time. Input: {{"time_string": "tomorrow at 9am"}}
5. schedule_meeting: Adds the travel schedule/flight to Google Calendar. Input: {{"title": "Goa Trip Day 1", "start_time": "[ISO_DATE]", "end_time": "[ISO_DATE]", "description": "Morning: Beach\nLunch: Seafood\nAfternoon: Relax"}}
6. delete_calendar_event: Deletes an existing event from Google Calendar by title. Input: {{"title": "Delhi Trip Day 1"}}

Always follow this EXACT format for your reasoning loop:
Thought: think about what you need to do next to fulfill the user's travel plans
Action: the name of the tool to use (MUST be one of the listed 5 tools)
Action Input: a valid JSON object input for the tool. Do NOT put anything else on this line.

IMPORTANT: You must WAIT for the Observation after outputting the Action Input. Do NOT generate the Final Answer in the same response as an Action!
If a tool like search_wikipedia returns broad/vague results, smoothly rely on your internal GPT knowledge to identify specific places instead of getting stuck in a search loop.
IMPORTANT: If you plan a multi-day trip, you MUST use the schedule_meeting tool separately for EVERY single day of the trip (e.g., Day 1, Day 2, Day 3). Do NOT just schedule the first day!

Once you have completely fulfilled the user's specific request (for example, if they only asked to delete an event, you are done after deleting it; if they asked to plan a trip, you are done after saving the itinerary and scheduling), write:
Thought: I know the final answer
Final Answer: your final response to the user.
"""

    def run(self, user_request, max_steps=18):
        prompt = self.system_prompt + f"\n\nUser Request: {user_request}\n"
        print(f"\n[Agent] Planning Travel: {user_request}\n" + "-"*50)
        
        for step in range(max_steps):
            response = call_llm(prompt, stop_sequences=["Observation:", "\nObservation"])
            response = response.strip()
            
            lines = response.split('\n')
            for line in lines:
                if line.startswith("Thought:"):
                    print(f"\033[94m[Agent] {line}\033[0m")
                elif line.startswith("Action:") or line.startswith("Action Input:"):
                    print(f"\033[93m[Agent] {line}\033[0m")
                elif line.startswith("Final Answer:"):
                    print(f"\033[92m[Agent] {line}\033[0m")
            
            import re
            action = None
            action_input = None
            try:
                action_line = [r for r in lines if r.startswith("Action:")]
                if action_line:
                    action = action_line[0].replace("Action:", "").strip()
                
                # Match the first JSON object using a non-greedy regex
                input_match = re.search(r"(\{.*?\})", response, re.DOTALL)
                if input_match:
                    action_input = json.loads(input_match.group(1))
                    
                    # Truncate response up to the end of the first JSON block so hallucinated subsequent thoughts/actions
                    # aren't preserved in the ReAct loop history. We only want to execute one action at a time.
                    response = response[:input_match.end()]
            except Exception: pass
                
            if not action or not action_input:
                if "Final Answer:" in response: break
                
            if not action or not action_input:
                observation = "Observation: Error parsing Action format."
                print(f"\033[91m[Agent] {observation}\033[0m")
                prompt += f"\n{response}\n{observation}\n"
                continue
                
            observation = "Observation: "
            print(f"\033[96m[Agent] Executing tool '{action}'...\033[0m")
            if action == "search_wikipedia":
                obs = search_wikipedia(action_input.get("query", ""))
            elif action == "calculator":
                obs = calculator(action_input.get("expression", ""))
            elif action == "save_file":
                obs = save_file(action_input.get("filename", "output.txt"), action_input.get("content", ""))
            elif action == "parse_time":
                obs = parse_time(action_input.get("time_string", ""))
            elif action == "schedule_meeting":
                obs = schedule_meeting(self.service, action_input.get("title", ""), action_input.get("start_time", ""), action_input.get("end_time", ""), action_input.get("description", ""))
            elif action == "delete_calendar_event":
                obs = delete_calendar_event(self.service, action_input.get("title", ""))
            else:
                obs = f"Error: Unknown tool '{action}'."
            
            observation += str(obs)
            print(f"\033[95m[Agent] {observation}\033[0m")
            prompt += f"\n{response}\n{observation}\n"
        print("-" * 50)

def main():
    if not os.getenv("OPENROUTER_API_KEY"):
        print("Warning: Please ensure you create a .env file with your OPENROUTER_API_KEY")
        
    try:
        service = get_calendar_service()
    except Exception as e:
        print(f"Calendar Auth Error: {str(e)}\n(Make sure credentials.json is in the folder)")
        return
        
    agent = TravelAgent(service)
    print("Welcome to the Ultimate Travel Planning Agent!")
    print("Type 'exit' to quit.\n")
    
    while True:
        try:
            req = input("You: ")
            if req.lower() in ['exit', 'quit']: break
            agent.run(req)
        except KeyboardInterrupt: break

if __name__ == '__main__':
    main()
