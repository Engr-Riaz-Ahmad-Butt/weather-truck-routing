/**
 * Suggestions for the origin and destination fields.
 *
 * Deliberately a static list rather than a geocoder-backed autocomplete:
 * Nominatim's usage policy prohibits autocomplete queries, and firing a
 * request per keystroke against a free community service would be both rude
 * and unreliable. A datalist gives the convenience with no API calls at all,
 * and the fields still accept any free text.
 *
 * Chosen for freight relevance -- major metros, port cities and interstate
 * junctions -- and for geographic spread, so demo trips cross real weather.
 */
export const CITY_SUGGESTIONS: string[] = [
  "Albuquerque, NM", "Amarillo, TX", "Atlanta, GA", "Baltimore, MD", "Billings, MT",
  "Birmingham, AL", "Bismarck, ND", "Boise, ID", "Boston, MA", "Buffalo, NY",
  "Casper, WY", "Charlotte, NC", "Cheyenne, WY", "Chicago, IL", "Cincinnati, OH",
  "Cleveland, OH", "Columbus, OH", "Dallas, TX", "Denver, CO", "Des Moines, IA",
  "Detroit, MI", "Duluth, MN", "El Paso, TX", "Flagstaff, AZ", "Fresno, CA",
  "Grand Junction, CO", "Houston, TX", "Indianapolis, IN", "Jacksonville, FL",
  "Kansas City, MO", "Knoxville, TN", "Laramie, WY", "Las Vegas, NV", "Lincoln, NE",
  "Little Rock, AR", "Los Angeles, CA", "Louisville, KY", "Memphis, TN", "Miami, FL",
  "Milwaukee, WI", "Minneapolis, MN", "Nashville, TN", "New Orleans, LA",
  "New York, NY", "Norfolk, VA", "Oklahoma City, OK", "Omaha, NE", "Orlando, FL",
  "Philadelphia, PA", "Phoenix, AZ", "Pittsburgh, PA", "Portland, OR", "Rapid City, SD",
  "Reno, NV", "Richmond, VA", "Sacramento, CA", "Salt Lake City, UT", "San Antonio, TX",
  "San Diego, CA", "San Francisco, CA", "Savannah, GA", "Seattle, WA", "Shreveport, LA",
  "Sioux Falls, SD", "Spokane, WA", "Springfield, MO", "St. Louis, MO", "Syracuse, NY",
  "Tampa, FL", "Toledo, OH", "Tucson, AZ", "Tulsa, OK", "Wichita, KS",
];
