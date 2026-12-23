while(<>){
	s/\s+$//;
	s/\'//g;
	print "$_\n";
}
