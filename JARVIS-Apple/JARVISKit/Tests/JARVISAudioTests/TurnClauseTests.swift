//  TurnClauseTests.swift
//
//  The words so far say whether the speaker still holds the floor: a turn
//  ending on "and" or "the" is not over; one that opened "even though" has
//  not reached its main clause; "not only" waits for its "but".

import Foundation
import Testing
@testable import JARVISAudio

extension OneAtATime {
@Suite struct TurnClauseTests {
    static let lexicon = ClauseLexicon(
        schema: ClauseLexicon.schemaName,
        openers: [.init(opens: "not only", resolvedBy: ["but"], strength: .extend),
                  .init(opens: "if", resolvedBy: ["then"], strength: .extend),
                  .init(opens: "even though", resolvedBy: [], strength: .extend),
                  .init(opens: "though", resolvedBy: [], strength: .extend)],
        danglingHeads: [.init(name: "conjunction", strength: .hold, words: ["and", "and then"]),
                        .init(name: "determiner", strength: .hold, words: ["the"]),
                        .init(name: "filler", strength: .hold, words: ["um", "you know"]),
                        .init(name: "preposition", strength: .extend, words: ["from", "moving from"]),
                        .init(name: "auxiliary", strength: .extend, words: ["can", "i can"])],
        leading: ["um", "so", "jarvis"])
    let judge = ClauseJudge(lexicon)!

    @Test func aTurnEndingOnAHeadIsHeldByItsClass() {
        #expect(judge.hold("open messages and")?.reason == "dangling_head:conjunction:and")
        #expect(judge.hold("open messages and then")?.word == "and then")           // the longest phrase
        #expect(judge.hold("send it to the")?.strength == .hold)
        #expect(judge.hold("I was thinking um")?.what == "filler")
        #expect(judge.hold("we are moving from")?.word == "moving from")
        #expect(judge.hold("yes I can")?.strength == .extend)                       // it may be finished
        #expect(judge.hold("open messages please") == nil)
        #expect(judge.hold("") == nil)
    }

    @Test func aClauseTheTurnOpensWithIsOpenAndOneInsideItIsNot() {
        #expect(judge.hold("um jarvis even though it rained")?.reason == "open_clause:even though:even though")
        #expect(judge.hold("we went out even though it rained") == nil)              // not how it began
        #expect(judge.hold("so though")?.what == "though")
    }

    @Test func aCorrelativeIsOpenUntilItsResolverFollowsIt() {
        #expect(judge.hold("I want not only the notes")?.kind == .openClause)
        #expect(judge.hold("not only the notes but the mail") == nil)
        #expect(judge.hold("but not only the notes")?.kind == .openClause)            // the resolver came BEFORE it
        #expect(judge.hold("if it rains then we stay") == nil)
    }

    @Test func aHoldOutranksAnExtend() {
        // An open clause (extend) and a dangling "and" (hold): the hold decides.
        #expect(judge.hold("even though it rained and")?.strength == .hold)
    }

    @Test func theWordsAreMatchedAsWordsCaseAndPunctuationAside() {
        #expect(judge.hold("Open Messages, AND") != nil)
        #expect(judge.hold("brandon") == nil)                                       // "and" inside a word is not "and"
    }

    @Test func theLexiconTravelsAsTheBackendWritesIt() throws {
        let json = #"{"schema":"turn_lexicon.1","language":"en","openers":[{"opens":"not only","resolved_by":["but"],"strength":"extend"}],"dangling_heads":[{"class":"conjunction","strength":"hold","words":["and"]}],"leading":["jarvis"]}"#
        let decoded = try JSONDecoder().decode(ClauseLexicon.self, from: Data(json.utf8))
        #expect(decoded.openers.first?.resolvedBy == ["but"] && decoded.danglingHeads.first?.name == "conjunction")
        var other = decoded
        other.schema = "turn_lexicon.9"
        #expect(ClauseJudge(other) == nil)
    }
}
}
