// What a SidePane with `phoneList` tells its Tabs on a phone: whether a section is open, and how to open or leave it.
import { createContext, useContext } from 'react'

export interface PhoneListState { opened: boolean; open: () => void; back: () => void }
export const PhoneListContext = createContext<PhoneListState | null>(null)
export const usePhoneList = () => useContext(PhoneListContext)
